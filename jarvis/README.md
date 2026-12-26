# JARVIS CORE（Phase 1）

話しかけると RAM に常駐する軽いしくみがすぐに返事をし、その裏で GPU の大きなモデルが本格的な答えを作る、Windows 用の音声アシスタントです。すべてパソコンの中だけで動きます。

Phase 1 で何を作り、なぜそう決めたかは [docs/phase1.md](docs/phase1.md) にあります。

## 必要なもの

- Windows 10（22H2 以降）か 11 の 64 ビット版
- NVIDIA の GPU（VRAM 8 GB 以上、ドライバ 551.61 以降）。なくても動きますが、本格的な答えが遅くなります。
- RAM 16 GB 以上、ディスクの空き 20 GB
- マイクとスピーカー（なければ文字だけで使えます）

## セットアップ

1. このリポジトリをダウンロードして展開し、中の `jarvis` フォルダを `C:\jarvis` のような短い場所に置きます。
2. `setup.bat` をダブルクリックします。「Windows によって PC が保護されました」と出たら、「詳細情報」→「実行」を選びます。

足りないものだけを、それぞれの公式の配布元から入れます。途中で止まっても、もう一度実行すれば続きから進みます。

| 入るもの | 役割 | ダウンロード |
|---|---|---|
| [uv](https://docs.astral.sh/uv/) と Python 3.13 | プログラムの実行 | 約 0.1 GB |
| [Ollama](https://ollama.com/) | AI モデルの実行 | 約 2.1 GB |
| sarashina2.2-0.5b | 即答用のモデル（CPU・RAM） | 約 0.5 GB |
| Qwen3.5 9B | 本格処理用のモデル（GPU） | 約 6.6 GB |
| ReazonSpeech k2 v2、Silero VAD | 音声認識、声の検出 | 約 0.2 GB |
| [VOICEVOX エンジン](https://github.com/VOICEVOX/voicevox_engine) | 音声合成（CPU 版）。VOICEVOX が入っていればそれを使います。 | 約 2.0 GB |

## 使い方

`jarvis.bat` をダブルクリックします。「起動しました。」と聞こえたら話しかけてください。

| すること | 方法 |
|---|---|
| 話しかける | そのまま話す。または文字を入力して Enter |
| 話しているのを止める | 何も入力せずに Enter |
| 作業も止める | 「ストップ」と言う。または `/stop` |
| もう一度聞く | 「もう一度言って」 |
| マイクのオン・オフ | 何も入力せずに Enter。「おやすみ」でもオフになります。 |
| 終了 | `/quit` か Ctrl+C |

- JARVIS が話している間、マイクは聞いていません（自分の声に反応しないようにするためです）。
- 1 分間会話がないとマイクはオフになります。
- 予定、天気、Web 検索、家電やパソコンの操作はまだできません。頼むと、できないと答えます。

文字だけで使うときは `jarvis.bat --text` です。

## 設定

`setup.bat` が作る `config.toml` をメモ帳などで開いて変えます。声、話す速さ、モデル、マイクの機器などを選べます。項目の説明は `config.example.toml` にもあります。

画像生成などで VRAM を空けたいときは `[expert]` の `keep_loaded = false` を使います。

## 確認手順

コマンドプロンプトで `jarvis` フォルダを開いて実行します。

1. そろっているか調べる。すべて `[OK]` なら使えます。

   ```bat
   jarvis.bat doctor
   ```

2. 速さとメモリ使用量を測る（2 分ほど）。結果は `data\bench` にも残ります。

   ```bat
   jarvis.bat bench
   ```

3. 1 時間動かし続けて、メモリが増え続けないか測る。「後半」の増加が 0 に近ければ正常です。

   ```bat
   jarvis.bat bench --soak 60
   ```

## うまくいかないとき

| 症状 | すること |
|---|---|
| 何か足りないと言われる | `setup.bat` をもう一度実行する |
| 声を拾わない、雑音に反応する | `config.toml` の `[mic]` で `sensitivity` を上げる、下げる |
| 話の途中で返事が始まる | `[mic]` の `end_silence` を 0.8 くらいにする |
| 別のマイクやスピーカーを使いたい | `[mic]` と `[voice]` の `device` に名前の一部を書く |
| 本格的な答えが遅い | `jarvis.bat bench` で「GPU に載っている割合」を見る。100% でなければ `[expert]` の `context` を小さくするか、`model = "qwen3.5:4b"` にして `setup.bat` を実行する |
| それ以外 | `data\logs\jarvis.log` に記録があります |

## ファイル構成

```text
jarvis/
├─ setup.bat / setup.ps1    必要なものを入れる
├─ jarvis.bat               起動
├─ config.example.toml      設定の見本
├─ docs/phase1.md           Phase 1 の範囲と、そう決めた理由
├─ src/jarvis/
│  ├─ __main__.py           コマンドの入り口
│  ├─ app.py                部品の組み立て、起動と終了
│  ├─ console.py            画面と文字入力
│  ├─ config.py             設定の読み込み
│  ├─ core/                 会話の中心（音声にも画面にも依存しない）
│  │  ├─ core.py            誰が答えるかを決め、返事と答えを届ける
│  │  ├─ instant.py         定型の返事と、依頼の見分け
│  │  ├─ quick.py           即答用モデル
│  │  ├─ expert.py          本格処理用モデル
│  │  ├─ tasks.py           裏で進む作業
│  │  ├─ conversation.py    会話の短期記憶
│  │  ├─ events.py          状態と発言の通知（画面はこれを受け取るだけ）
│  │  ├─ ollama.py          Ollama との通信
│  │  └─ text.py            文の区切り、読み上げ用の整形
│  ├─ voice/                音声
│  │  ├─ audio.py           マイクとスピーカー
│  │  ├─ vad.py             話し始めと話し終わりの検出
│  │  ├─ stt.py             音声認識
│  │  ├─ listener.py        マイクの音を発言にする
│  │  ├─ tts.py             音声合成（VOICEVOX）
│  │  └─ speaker.py         読み上げの順番と中断
│  ├─ services.py           Ollama と VOICEVOX の自動起動
│  ├─ install.py / downloads.py   setup の中身
│  ├─ doctor.py             doctor の中身
│  └─ bench.py / system.py  bench の中身
├─ tests/                   自動テスト
└─ e2e/                     本物のモデルと音声機器で会話するテスト
```

## 開発

```bash
uv sync
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
```

## 使っているもの

| もの | ライセンス |
|---|---|
| [sarashina2.2-0.5b-instruct-v0.1](https://huggingface.co/sbintuitions/sarashina2.2-0.5b-instruct-v0.1) | MIT |
| [Qwen3.5 9B](https://ollama.com/library/qwen3.5) | Apache-2.0 |
| [ReazonSpeech k2 v2](https://huggingface.co/reazon-research/reazonspeech-k2-v2) | Apache-2.0 |
| [Silero VAD](https://github.com/snakers4/silero-vad) | MIT |
| [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) | Apache-2.0 |
| [VOICEVOX](https://voicevox.hiroshiba.jp/) | [利用規約](https://voicevox.hiroshiba.jp/term/) |

声は「VOICEVOX:青山龍星」です。録音などを公開するときは、このクレジットを付けてください。
