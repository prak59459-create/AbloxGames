// Internet rooms: a game's own encrypted stream, passed through the
// database in numbered pieces (Net/CloudRelay.swift).
//
// Nothing about a game changes for the internet. An iPad host listens as it
// always does and its relay hands each guest's pieces to that listener; an
// iPad guest connects to a door on itself that hands its bytes to the
// database. A browser sits straight on the pieces instead: its TLS (tls13.ts)
// reads and writes them directly, as a guest or as a host. The bytes are the
// TLS stream keyed by the room code, so the database carries only what it
// cannot read.
//
//   guest ⇄ relay/<room>/up|down/<link> ⇄ host
//
// One "link" per connection; a reconnect is simply a new link.
import { CloudIDs, CloudMirror, CloudPath, RelayInbox, RelayOutbox, jsonObject, serverTime, type Json } from '../core/model/cloud';
import { CloudError, type CloudDatabase, type CloudStream } from './cloud';

/** The room is no longer in the list: its host has gone. */
export class RoomClosedError extends Error {
  constructor() {
    super('That room has closed.');
    this.name = 'RoomClosedError';
  }
}

/** Bytes both ways between two ends, however they travel. */
export interface BytePipe {
  write(bytes: Uint8Array): void;
  /** Bytes from the other end, in order. */
  onData: (bytes: Uint8Array) => void;
  close(): void;
  /** Called once, when the pipe ends (either end, or a write that would not go). */
  whenClosed(handler: () => void): void;
  readonly isClosed: boolean;
}

/**
 * Everything one end has to write to the relay: each pipe's next piece, and
 * the pieces read that are to be deleted. A browser has only six
 * connections to the database (HTTP/1.1) and its streams hold some of them;
 * a request for every piece and every delete queued behind one another, and
 * what was said arrived seconds later. Now there are at most three requests
 * at a time, each carrying whatever gathered while the ones before were on
 * their way, and deletes go together in a request of their own, a few times
 * a second, behind the pieces.
 *
 * Each request writes under one link only (`up/<link>` or `down/<link>`),
 * so a stream sees keys of a single step, as an iPad reads them.
 */
export class RelayCourier {
  /** Requests at once: with a stream or two, five of the six connections at most, one left for the room's listing. */
  static readonly maximumInFlight = 3;
  /** How often read pieces are cleared (milliseconds). */
  static readonly removalInterval = 250;

  private pipes = new Set<RelayPipe>();
  /** Read pieces to delete, by the link they are under. */
  private removals = new Map<string, Set<string>>();
  private inFlight = 0;
  /** Pipes take turns going first, so a busy one cannot fill every request. */
  private turn = 0;
  private lastRemoval = 0;
  private removalTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(private readonly database: CloudDatabase) {}

  add(pipe: RelayPipe): void {
    this.pipes.add(pipe);
    this.flush();
  }

  forget(pipe: RelayPipe): void {
    this.pipes.delete(pipe);
    // Its link is cleared as a whole when it ends.
    this.removals.delete(pipe.inPath);
  }

  /** Read pieces under `path` to clear. */
  remove(path: string, keys: string[]): void {
    const set = this.removals.get(path) ?? new Set<string>();
    for (const k of keys) set.add(k);
    this.removals.set(path, set);
    this.flush();
  }

  flush(): void {
    while (this.inFlight < RelayCourier.maximumInFlight) {
      const pieces = this.nextPieces();
      if (pieces) { this.start(pieces.path, pieces.values, pieces.pipe); continue; }
      const removals = this.nextRemovals();
      if (removals) { this.start(removals.path, removals.values, null); continue; }
      return;
    }
  }

  private nextPieces(): { path: string; values: Record<string, Json>; pipe: RelayPipe } | null {
    const pipes = [...this.pipes];
    for (let i = 0; i < pipes.length; i++) {
      const pipe = pipes[(i + this.turn) % pipes.length];
      // Whatever the pipe gathered since its last piece goes as one.
      const piece = pipe.takePiece();
      if (!piece) continue;
      this.turn = (this.turn + i + 1) % pipes.length;
      return { path: pipe.outPath, values: { [piece.key]: piece.base64 }, pipe };
    }
    return null;
  }

  private nextRemovals(): { path: string; values: Record<string, Json> } | null {
    const first = this.removals.entries().next();
    if (first.done) return null;
    const wait = this.lastRemoval + RelayCourier.removalInterval - Date.now();
    if (wait > 0) {
      this.removalTimer ??= setTimeout(() => { this.removalTimer = null; this.flush(); }, wait);
      return null;
    }
    const [path, keys] = first.value;
    this.removals.delete(path);
    this.lastRemoval = Date.now();
    const values: Record<string, Json> = {};
    for (const k of keys) values[k] = null;
    return { path, values };
  }

  private start(path: string, values: Record<string, Json>, pipe: RelayPipe | null): void {
    this.inFlight += 1;
    if (pipe) pipe.sending += 1;
    void this.send(path, values, pipe).finally(() => {
      this.inFlight -= 1;
      if (pipe) pipe.sending -= 1;
      this.flush();
    });
  }

  private async send(path: string, values: Record<string, Json>, pipe: RelayPipe | null): Promise<void> {
    for (let tries = 1; ; tries++) {
      // A pipe that has ended takes nothing more; what it had is gone with it.
      if (pipe?.isClosed) return;
      try {
        await this.database.update(path, values);
        return;
      } catch {
        // A delete that will not go is harmless (the link has ended); a piece that will not go ends its pipe.
        if (!pipe) return;
        if (tries >= 5) { pipe.close(); return; }
        await new Promise((r) => setTimeout(r, tries * 400));
      }
    }
  }
}

/**
 * One connection's two directions through the database. What is written is
 * gathered into numbered pieces and sent by the courier; the other end puts
 * them back in order by their numbers, and pieces read are deleted.
 */
export class RelayPipe implements BytePipe {
  private receiver: ((bytes: Uint8Array) => void) | null = null;
  /** Bytes that came before anyone was listening (the room's key takes a moment to make). */
  private early: Uint8Array[] = [];
  private outbox = new RelayOutbox();
  private inbox = new RelayInbox();
  /** Requests carrying a piece of this pipe now. */
  sending = 0;
  private started = false;
  private closed = false;
  private handlers: (() => void)[] = [];

  constructor(private readonly courier: RelayCourier, readonly outPath: string, readonly inPath: string) {}

  get isClosed(): boolean { return this.closed; }
  get bytesWaiting(): number { return this.outbox.pendingBytes; }
  /** Everything written has reached the database. */
  get isIdle(): boolean { return this.sending === 0 && this.outbox.isEmpty; }

  get onData(): (bytes: Uint8Array) => void { return this.receiver ?? (() => {}); }
  set onData(handler: (bytes: Uint8Array) => void) {
    this.receiver = handler;
    for (const bytes of this.early.splice(0)) handler(bytes);
  }

  /** Writes are held until the link is claimed. */
  start(): void {
    this.started = true;
    this.courier.add(this);
  }

  write(bytes: Uint8Array): void {
    if (this.closed) return;
    this.outbox.append(bytes);
    if (this.started) this.courier.flush();
  }

  /** The next piece to send, for the courier: everything written since the last. */
  takePiece(): { key: string; base64: string } | null {
    if (!this.started || this.closed) return null;
    return this.outbox.take();
  }

  /** Everything waiting under this link in the database, to this end; then the pieces read are deleted. */
  deliver(pieces: Record<string, Json>): void {
    if (this.closed) return;
    const ready = this.inbox.receive(pieces);
    if (ready.length) {
      if (this.receiver) this.receiver(ready); else this.early.push(ready);
    }
    const consumed = this.inbox.takeConsumed();
    if (!consumed.length || this.closed) return;
    this.courier.remove(this.inPath, consumed);
  }

  whenClosed(handler: () => void): void {
    if (this.closed) handler(); else this.handlers.push(handler);
  }

  close(): void {
    if (this.closed) return;
    this.closed = true;
    this.courier.forget(this);
    for (const h of this.handlers.splice(0)) {
      try { h(); } catch { /* one listener's trouble is not the others' */ }
    }
  }
}

// MARK: - A guest's side

/**
 * A browser joining an internet room: claims a link (the rules let only its
 * guest write it), then reads what the host sends down it and writes what it
 * sends up. The host ending the connection removes the link, which ends it here too.
 */
export async function openGuestLink(database: CloudDatabase, room: string): Promise<RelayPipe> {
  if (!CloudPath.isSafeKey(room)) throw new Error('not a room');
  const uid = await database.auth.signIn();
  const link = CloudIDs.newLinkID();
  try {
    await database.put(CloudPath.link(room, link), { guest: uid, at: serverTime });
  } catch (e) {
    // The rules let a guest claim a link only while the room is listed: refused means it has closed.
    if (e instanceof CloudError && e.kind === 'denied') throw new RoomClosedError();
    throw e;
  }
  const pipe = new RelayPipe(new RelayCourier(database), CloudPath.up(room, link), CloudPath.down(room, link));
  const streams: CloudStream[] = [];
  pipe.whenClosed(() => {
    for (const s of streams) s.stop();
    void (async () => {
      await database.delete(CloudPath.up(room, link)).catch(() => {});
      await database.delete(CloudPath.down(room, link)).catch(() => {});
      await database.delete(CloudPath.link(room, link)).catch(() => {});
    })();
  });

  const down = new CloudMirror();
  streams.push(database.stream(CloudPath.down(room, link), (event) => {
    down.apply(event);
    pipe.deliver(jsonObject(down.value) ?? {});
  }));
  // Whether the host has ended the connection is asked now and then, not streamed: a stream
  // holds one of the browser's six connections to the database for as long as it is open.
  let seen = false;
  let closing: ReturnType<typeof setTimeout> | null = null;
  const watch = setInterval(() => {
    void database.get(CloudPath.link(room, link)).then((claim) => {
      if (claim !== null) seen = true;
      return seen && claim === null;
    }, (e) => e instanceof CloudError && e.kind === 'denied').then((ended) => {
      // The host ended the connection (gone, or no longer ours to read). Its last pieces come
      // on the other stream, which is not in step with this, so they are given a moment first.
      if (ended && !closing && !pipe.isClosed) closing = setTimeout(() => pipe.close(), 1500);
    });
  }, RelayHost.watchInterval);
  pipe.whenClosed(() => clearInterval(watch));
  pipe.whenClosed(() => { if (closing) clearTimeout(closing); });
  pipe.start();
  return pipe;
}

// MARK: - The host's side

/**
 * A browser hosting an internet room: each guest's link becomes a pipe,
 * handed to `onLink` for the room's TLS to listen on.
 */
export class RelayHost {
  /** A new guest's connection. */
  onLink: (link: string, pipe: RelayPipe) => void = () => {};
  static readonly maximumLinks = 64;
  /** How often the links are looked at, for guests who have left (milliseconds). */
  static readonly watchInterval = 3000;

  private pipes = new Map<string, RelayPipe>();
  /** Links that have ended, never reopened by a late piece. */
  private finished = new Set<string>();
  /** Links the list has shown: only one that was listed and is gone has ended. */
  private listed = new Set<string>();
  private streams: CloudStream[] = [];
  private stopped = false;
  /** Every guest's pieces go out together. */
  private readonly courier: RelayCourier;

  constructor(private readonly database: CloudDatabase, readonly room: string) {
    this.courier = new RelayCourier(database);
  }

  get linkCount(): number { return this.pipes.size; }

  start(): void {
    const up = new CloudMirror();
    this.streams.push(this.database.stream(CloudPath.upAll(this.room), (event) => {
      up.apply(event);
      this.update(jsonObject(up.value) ?? {});
    }));
    // A guest who leaves removes their link: their connection here goes too. Looked at now and
    // then rather than streamed, which would hold one of the browser's six connections to the database.
    const watch = setInterval(() => {
      if (this.stopped) return;
      this.database.get(CloudPath.links(this.room)).then((links) => {
        if (!this.stopped) this.closeLinks(new Set(Object.keys(jsonObject(links) ?? {})));
      }, () => {});
    }, RelayHost.watchInterval);
    this.streams.push({ stop: () => clearInterval(watch) });
  }

  /**
   * Stops taking new links and closes every one. With `drain`, what is
   * still on its way out (the news that the room is moving, a goodbye) is
   * given up to that many seconds to reach the database first.
   */
  async stop(drain = 0): Promise<void> {
    if (this.stopped) return;
    this.stopped = true;
    if (drain > 0) {
      // A moment for the last messages to be sealed and handed to the pipes.
      await new Promise((r) => setTimeout(r, 300));
      const deadline = Date.now() + drain * 1000;
      while (Date.now() < deadline && [...this.pipes.values()].some((p) => !p.isClosed && !p.isIdle)) {
        await new Promise((r) => setTimeout(r, 50));
      }
    }
    for (const s of this.streams.splice(0)) s.stop();
    for (const pipe of [...this.pipes.values()]) pipe.close();
    this.pipes.clear();
  }

  private closeLinks(open: Set<string>): void {
    // The two streams are not in step, so an old list can arrive after a new guest's first piece.
    for (const [link, pipe] of this.pipes) if (this.listed.has(link) && !open.has(link)) pipe.close();
    this.listed = new Set([...this.listed].filter((l) => this.pipes.has(l)));
    for (const l of open) this.listed.add(l);
  }

  private update(links: Record<string, Json>): void {
    if (this.stopped) return;
    for (const [link, pieces] of Object.entries(links)) {
      if (!CloudPath.isSafeKey(link) || this.finished.has(link)) continue;
      const pipe = this.pipes.get(link) ?? this.open(link);
      pipe?.deliver(jsonObject(pieces) ?? {});
    }
  }

  private open(link: string): RelayPipe | null {
    if (this.pipes.size >= RelayHost.maximumLinks) return null;
    const pipe = new RelayPipe(this.courier, CloudPath.down(this.room, link), CloudPath.up(this.room, link));
    pipe.whenClosed(() => {
      this.pipes.delete(link);
      this.finished.add(link);
      const room = this.room, database = this.database;
      void (async () => {
        await database.delete(CloudPath.down(room, link)).catch(() => {});
        await database.delete(CloudPath.up(room, link)).catch(() => {});
        await database.delete(CloudPath.link(room, link)).catch(() => {});
      })();
    });
    this.pipes.set(link, pipe);
    pipe.start();
    this.onLink(link, pipe);
    return pipe;
  }
}
