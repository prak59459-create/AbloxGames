// How quickly a room answers over a network like the real one: every
// request to the database takes 70 ms there and back (a browser in Japan,
// the database in Singapore), a change reaches a stream 35 ms after it is
// made, and each browser has six connections to the database at once
// (HTTP/1.1), two of them held by the streams it reads. Both players move
// twenty times a second, as in a game, while the guest measures its ping.
import { afterEach, describe, expect, it } from 'vitest';
import './helpers';
import { blankWorld } from './runtimeHelpers';
import { FakeFirebase } from './fakeFirebase';
import { defaultProfile } from '../src/core/model/avatar';
import { CloudSettings } from '../src/core/model/cloud';
import { v3 } from '../src/core/model/math';
import { playerSnapshot } from '../src/core/model/player';
import { useLanguageForTests } from '../src/i18n';
import { InternetRooms } from '../src/net/internet';
import { PlaySession } from '../src/play/session';

useLanguageForTests('en');

class MemoryStorage {
  private map = new Map<string, string>();
  getItem(k: string) { return this.map.get(k) ?? null; }
  setItem(k: string, v: string) { this.map.set(k, String(v)); }
  removeItem(k: string) { this.map.delete(k); }
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const until = async (check: () => boolean, what: string, ms = 30000) => {
  const start = Date.now();
  while (!check()) {
    if (Date.now() - start > ms) throw new Error('timed out waiting for ' + what);
    await sleep(10);
  }
};

/** One browser's way to the database: six connections, a stream keeping its own until it ends. */
function browserNetwork(fake: FakeFirebase, oneWay: number) {
  let free = 6;
  const waiting: (() => void)[] = [];
  const acquire = async () => {
    if (free > 0) { free--; return; }
    await new Promise<void>((r) => waiting.push(r));
  };
  const release = () => {
    const next = waiting.shift();
    if (next) next(); else free++;
  };
  return async (input: string, init: RequestInit = {}): Promise<Response> => {
    await acquire();
    const streaming = new Headers(init.headers).get('Accept') === 'text/event-stream';
    try {
      await sleep(oneWay);
      const response = await fake.fetch(input, init);
      if (streaming && response.body) {
        // Each change arrives oneWay after it was made: delayed, in order, not queued behind the one before.
        const delayed = response.body.pipeThrough(new TransformStream<Uint8Array, Uint8Array>({
          transform: (chunk, controller) => { setTimeout(() => { try { controller.enqueue(chunk); } catch { /* ended */ } }, oneWay); },
          flush: async () => { await sleep(oneWay + 1); },
        }));
        let released = false;
        const done = () => { if (!released) { released = true; release(); } };
        init.signal?.addEventListener('abort', done, { once: true });
        if (init.signal?.aborted) done();
        return new Response(delayed, { status: response.status, headers: response.headers });
      }
      if (streaming) {
        let released = false;
        const done = () => { if (!released) { released = true; release(); } };
        init.signal?.addEventListener('abort', done, { once: true });
        if (init.signal?.aborted) done();
        return response;
      }
      const body = await response.arrayBuffer();
      await sleep(oneWay);
      release();
      return new Response(response.status === 204 ? null : body, { status: response.status, headers: response.headers });
    } catch (e) {
      if (!streaming) release();
      throw e;
    }
  };
}

let cleanup: (() => void)[] = [];
afterEach(() => { for (const c of cleanup.splice(0)) c(); });

describe('a room over a slow line', () => {
  for (const shared of [false, true]) it(shared ? 'answers as quickly with both players in tabs of one browser, sharing its six connections' : 'answers within a few round trips to the database, however busy', { timeout: 60_000 }, async () => {
    const oneWay = 35;
    const fake = new FakeFirebase();
    fake.latency = () => 0;
    const settings = new CloudSettings();
    settings.allowInternetPlay = true;
    const one = browserNetwork(fake, oneWay);
    const make = (id: string, name: string) => {
      const internet = new InternetRooms(settings, new MemoryStorage() as unknown as Storage, shared ? one : browserNetwork(fake, oneWay));
      const session = new PlaySession(id, { ...defaultProfile(), displayName: name });
      session.saveStore = null;
      cleanup.push(() => { session.leave(); internet.stop(); });
      return { internet, session };
    };
    const a = make('AAAAAAAA-0000-4000-8000-00000000000A', 'Hana');
    const b = make('BBBBBBBB-0000-4000-8000-00000000000B', 'Gus');
    const world = blankWorld();
    world.name = 'Field';
    const room = a.session.hostRoom(world);
    await a.internet.host(room, world, a.session.profile);
    const rooms = await b.internet.refreshRooms();
    b.session.joinRoom(b.internet.route(rooms[0]));
    await until(() => b.session.role === 'joined', 'the guest to be in');

    // Both move twenty times a second; the host's position says when it moved.
    const t0 = Date.now() - 10;
    let stop = false;
    const moving = (async () => {
      let step = 0;
      while (!stop) {
        step++;
        a.session.publishLocalTransform(playerSnapshot(a.session.localPeerID, { position: v3(Date.now() - t0, 1, 0) }));
        b.session.publishLocalTransform(playerSnapshot(b.session.localPeerID, { position: v3(step, 1, 0) }));
        await sleep(50);
      }
    })();
    const delays: number[] = [];
    const pings: number[] = [];
    const start = Date.now();
    let lastPing: number | null = null;
    while (Date.now() - start < 10_000) {
      const host = b.session.otherPlayers.find((p) => p.peerID === a.session.localPeerID);
      if (host && host.position.x > 1) delays.push(Date.now() - t0 - host.position.x);
      const ping = b.session.pingMilliseconds;
      if (ping !== null && ping !== lastPing) { pings.push(ping); lastPing = ping; }
      await sleep(25);
    }
    stop = true;
    await moving;
    const average = (xs: number[]) => Math.round(xs.reduce((s, x) => s + x, 0) / Math.max(1, xs.length));
    const late = delays.slice(delays.length / 2);
    console.log(`ping ${pings.join(', ')} ms; the host's moves arrive ${average(late)} ms later (worst ${Math.max(...late)})`);
    // A request (70 ms) and a stream (35 ms) each way, and a request already on its way to wait behind.
    // Before, every piece and every delete was its own request: a second and more in one browser.
    expect(Math.max(...pings.slice(1))).toBeLessThan(450);
    expect(average(late)).toBeLessThan(250);
    expect(fake.realRefusals).toEqual([]);
  });
});
