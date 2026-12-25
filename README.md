# LAST MODEL

AI同士の10ステージ脱落戦を、自動で進行・採点・記録するCLIハーネス。Python 3.11以上だけで動く(追加パッケージなし)。

| ステージ | テーマ | 内容 | 採点 | 生存 |
|---|---|---|---|---|
| 1 論破の決闘 | 論理 | 全員が立論し、1体を指名して攻撃。攻撃された側は防御する | GMが名前を伏せて2回採点した平均。勝てば相手から2枚奪う | 7 |
| 2 二つの真実と一つの嘘 | 知識 | 嘘を混ぜて出題し、枚数を賭けて見破る | 計算(事実確認だけGM) | 6 |
| 3 名探偵の三問 | 推論 | 嘘つき探し、並び順、道順の数 | 計算(毎回作る、答えが1つの問題) | 6 |
| 4 未知の星の砲台 | 物理 | 性質の分からない星で試し撃ちし、本番の着地点を予測 | シミュレーションとの誤差 | 6 |
| 5 採用コンペ | 技術 | 仕事の処理順を決める式を作る。最も良い式を採用 | 隠した12問での成績 | 5 |
| 6 孤独な数字 | 読み合い | 1〜10で被らなければ獲得。全員被りは1回だけ選び直す | 計算 | 5 |
| 7 裏切りの金庫 | 協力 | 投資の合計が1体平均5枚以上なら2倍、届かなければ失う | 計算 | 5 |
| 8 AI裁判 | 説得 | 演説のあと追放投票。1票で-5枚 | 計算 | 4 |
| 9 密談の取引 | 交渉 | 全員と1対1で2往復会話し、10枚を分け合う | 計算 | 2 |
| 10 五つの塔 | 戦略 | 兵士を配分する決勝 | 計算 | 1 |

8体が全員コピペ参加なら、振り返りを含めて1局100回ほど中継する。参加者を絞るか、`labs.py` と `engine.py` の `STAGES` を見直すと減らせる。
AIが作った式は、Pythonとしては実行しない。許可した計算だけを `labs.py` が解釈する。

分かったことは [KNOWLEDGE.md](KNOWLEDGE.md)、終わった対局の記録は [records/](records/) にある。

## 始め方
```bash
python3 lm.py new --mock             # まず模擬AIで動作確認(API不要)
python3 lm.py play

python3 lm.py check                  # 全員OKか確認
python3 lm.py web                    # 回答を登録する画面を開く
```
Claude Codeで進行する場合は、このフォルダで `claude` を起動し「ゲーム開始」と送る(手順は CLAUDE.md)。

## コピペでの進め方 (APIキー不要)
既定では、参加者は全員が手動(Webチャット)、GMだけが `claude` コマンドで自動。
1. ターミナルで `python3 lm.py web` を起動したままにし、AIごとに新しいチャットを1つ開く(Web検索とメモリーはオフ。一時チャットは閉じると消えるので注意)
2. Claude Codeに「ゲーム開始」と送る。対局が作られ、画面に文面が出る
3. 画面で「文面をコピー」→ AIに貼り付けて送信 → 回答をコピーして貼り付け →「登録」
4. 全員分を登録したら、Claude Codeに「次へ」と送る。決着と振り返りまで3と4を繰り返す
5. 同じAIには、最後まで同じチャットを使い続ける

Claude Codeを使わず画面だけで進めるなら `web --auto`。その間はCLIで同じ対局を進めないこと。
画面の終了は Ctrl+C。対局は保存される。127.0.0.1 だけで動き、外部からは開けない。

## CLIだけで進める
`new` で対局を作り、`relay` を繰り返す(1回で1ステージ、決着後は振り返り)。文面は自動でクリップボードに入り、回答をコピーして Enter で登録。`q` で中断できる。
クリップボード操作はWindows専用で、他の環境では `step` / `prompt` / `reply` を使う。
メモは `note "Grokがまた裏切った"`、通算成績は `stats`。

## その他の操作
- 全員が自動参加のとき: `step` で1ステージ、`play` で決着まで、`review` で振り返り
- キーがないAIを手動参加にする: `new --fallback-manual`
- 参加者を絞る: `new --players "Claude,Gemini,Copilot"`
- 送信文面も画面に出す: `step --show-prompts`
- 対局中にAPIが使えなくなった: `switch Grok` で手動に変更

## 接続の種類 (config.json の provider)
| type | 用途 |
|---|---|
| openai | OpenAI互換API。ローカルLLMも可: `{"type":"openai","base_url":"http://localhost:11434/v1","model":"モデル名"}` |
| cli | 標準入力で文面を受け、標準出力に答えるコマンド |
| manual | Webチャットへのコピペ |
| mock | 動作確認用の乱数 |

APIで自動化する例(従量課金)。`.env` にキーを書き、`models Gemini` でモデル名を調べて `model` に記入する:
`{"type":"openai","base_url":"https://generativelanguage.googleapis.com/v1beta/openai","key_env":"GEMINI_API_KEY","model":"モデル名"}`

| AI | base_url | key_env |
|---|---|---|
| ChatGPT | https://api.openai.com/v1 | OPENAI_API_KEY |
| Gemini | https://generativelanguage.googleapis.com/v1beta/openai | GEMINI_API_KEY |
| Grok | https://api.x.ai/v1 | XAI_API_KEY |
| DeepSeek | https://api.deepseek.com | DEEPSEEK_API_KEY |
| Mistral Vibe | https://api.mistral.ai/v1 | MISTRAL_API_KEY |
| Qwen | https://dashscope-intl.aliyuncs.com/compatible-mode/v1 | DASHSCOPE_API_KEY |

ChatGPTをAPIではなくCodex CLIで動かす例:
`{"type":"cli","cmd":["codex","exec","--ephemeral","--skip-git-repo-check","--sandbox","read-only"],"stdin_arg":"-"}`
Codexはファイルを読めるため、対局データを覗ける余地が残る。厳密に比べるならAPIを使う。
claude の既定設定はツールをすべて無効にしている。

## 記録 (runs/<対局ID>/)
| ファイル | 内容 |
|---|---|
| events.jsonl | 正本。全送受信、行動、狙い、違反、結果、観察 |
| report.md | 人が読む対局記録。ステージごとに自動更新 |
| transcripts/ | AIごとの全送受信 |
| notes.md | 主催者の観察メモ |
| human_review.md | 主催者レビューの記入欄(記入後に `report`) |
| run.json / secret.json | 設定とハッシュ / 秘密の数字 |

中断しても `step` で続きから再開する。中継ミスは `redo` で、その回答の直前から別の対局としてやり直す。
ルールを変える前の対局は、記録を読めるが続きは進められない。通信障害は一時停止として扱い、反則にはしない。

## ルールの補足 (チャットで決めた内容に足した細則)
- 回答はJSONに統一し、非公開の狙い(aim)も1文で書かせる
- 予備数字の差まで同じなら、開始時に決まった乱数で決める
- ステージ2の事実確認は、作者名を伏せてGMが行う。判定不能なら減点しない
- 「嘘」が本当だった場合も-10枚。無効になった出題は、他の参加者の得点にも使わない
- 8体以外でも動く。生存枠は各ステージ終了時に 7→6→6→6→5→5→5→4→2→1 で、すでに枠内なら脱落なし

## 結果を読むときの注意
- 1局では運の影響が大きい。能力の比較には、同じ設定で繰り返して `stats` を見る
- GMはClaudeで、参加者にもClaudeがいる。得点計算はコードだが、観察と総評には偏りが出うる。気になる場合は `gm` を別のAIにする
- API、CLI、Webチャットでは同じAIでも条件が違う
