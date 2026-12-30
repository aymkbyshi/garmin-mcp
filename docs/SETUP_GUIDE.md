# ChatGPTからGarminのデータを使うためのMCPサーバー構築手順

自前のMCPサーバーを作り、ChatGPTのカスタムコネクタからGarmin Connectのデータを読み取れるようにする手順です。

## 全体像

```
ChatGPT (Developer mode)
   │  MCP over HTTPS + OAuth
   ▼
Fly.io: https://<APP_NAME>.fly.dev/mcp   ← 自前のMCPサーバー（Python / FastMCP）
   │  GitHub OAuthで本人確認（許可したGitHubユーザーだけ）
   │  Garminトークン（ボリュームに保存し、自動で更新）
   ▼
Garmin Connect（非公式API：python-garminconnect）
```

以下では、次のプレースホルダーを自分の値に読み替えてください。

| プレースホルダー | 内容 | 例 |
|---|---|---|
| `<APP_NAME>` | Fly.ioのアプリ名（世界で一意） | `garmin-mcp-yourname` |
| `<GITHUB_USER>` | ツールの利用を許可するGitHubユーザー名（複数ならカンマ区切り） | `octocat` |
| `<REGION>` | Fly.ioのリージョン | `nrt`（東京） |

## 前提

- macOSかLinuxの手元マシン（Garminへのログインは必ず手元で行います）
- [uv](https://docs.astral.sh/uv/) と Python 3.13以上
- Garmin Connectのアカウント
- GitHubアカウント
- Fly.ioのアカウント（少額の課金があります）
- ChatGPTの有料プラン（Developer modeとカスタムコネクタが使えるもの）

## 1. 技術の選び方

| 項目 | 選択 | 理由 |
|---|---|---|
| Garminへのアクセス | `garminconnect`（0.3.23以降） | Garmin公式のAPIは企業向けで審査がある。以前の定番 `garth` は2026年3月のGarmin側のログイン変更で開発終了。0.3.23以降は `garth` を使わない新しい認証方式に対応している |
| MCPサーバー | `fastmcp` | HTTP配信とOAuthの機能が最初から入っている |
| ChatGPTからの認証 | GitHub OAuthと、許可するユーザーの限定 | ChatGPTのカスタムコネクタで選べる認証は「OAuth」か「認証なし」だけで、APIキーをヘッダーに付ける方式は使えない |
| ホスティング | Fly.io（ボリューム1GB） | トークンは更新のたびに書き換わるので、永続化できるディスクが必要 |

## 2. コードの構成

```
garmin-mcp/
├── garmin_mcp/
│   ├── login.py          # 手元で1回だけ実行するGarminログイン（MFA対応）
│   ├── garmin_client.py  # Garminのセッション管理（トークン読み込み・再ログイン・429処理）
│   └── server.py         # MCPサーバー本体（ツール定義と認証）
├── Dockerfile
├── fly.toml
├── .env.example
└── pyproject.toml
```

`pyproject.toml` に2つのコマンドを登録します。

```toml
[project.scripts]
garmin-mcp = "garmin_mcp.server:main"
garmin-login = "garmin_mcp.login:main"
```

### 実装のポイント

- **login.py**
  - メールアドレスとパスワードを対話で受け取り（`GARMIN_EMAIL` / `GARMIN_PASSWORD` でも可）、MFAコードの入力にも対応する。
  - 取得したトークンを `~/.garmin-mcp/garmin_tokens.json` にパーミッション0600で保存する。
- **garmin_client.py**
  - トークンファイルのパスは `GARMIN_TOKEN_PATH` で変えられるようにする。
  - ファイルがなければ、環境変数 `GARMIN_TOKENS` の中身をファイルに書き出す。以後はそのファイルを更新しながら使う。
  - 認証エラーのときは1回だけ再ログインする。回数制限（429）のときは分かりやすいエラーを返す。
- **server.py**
  - ツールはすべて読み取り専用にする。例：日次サマリー、アクティビティの一覧と詳細、睡眠、HRV、ストレス、心拍、Body Battery、トレーニングステータス、レース予測、体組成、期間トレンド。
  - ChatGPTに大きすぎるデータを渡さないよう、長い時系列データは既定で省略し、期間指定に上限（例：92日）を設ける。
  - 認証は `GitHubProvider` と `AuthMiddleware` で行い、`ALLOWED_GITHUB_LOGINS` に含まれないユーザーはツールを呼べないようにする。
  - `AUTH_MODE=none` のときは認証なしで動かす（ローカル確認専用）。

### 環境変数

| 変数 | 必須 | 内容 |
|---|---|---|
| `AUTH_MODE` | | `github`（既定）か `none` |
| `BASE_URL` | github時 | `https://<APP_NAME>.fly.dev` |
| `GITHUB_CLIENT_ID` | github時 | GitHub OAuth AppのClient ID |
| `GITHUB_CLIENT_SECRET` | github時 | GitHub OAuth AppのClient Secret |
| `ALLOWED_GITHUB_LOGINS` | github時 | 許可するGitHubユーザー名（カンマ区切り） |
| `JWT_SIGNING_KEY` | github時 | ランダムな文字列（`openssl rand -hex 32`） |
| `GARMIN_TOKENS` | 初回 | `garmin_tokens.json` の中身 |
| `GARMIN_TOKEN_PATH` | | トークンの保存先（Flyでは `/data/garmin_tokens.json`） |
| `TZ_NAME` | | タイムゾーン（既定 `Asia/Tokyo`） |
| `HOST` / `PORT` | | 待ち受けアドレス（既定 `0.0.0.0:8000`） |

## 3. 構築手順

### 3-1. プロジェクトを作る

```bash
mkdir ~/garmin-mcp && cd ~/garmin-mcp
uv init --app --python 3.13
uv add garminconnect fastmcp
```

2章の構成でコードを書きます。

### 3-2. Garminにログインする（手元のマシンで）

```bash
uv run garmin-login
```

- データセンターのIPからだとGarminにブロックされることがあるため、ログインは必ず手元で行います。
- サーバーにはパスワードを置かず、トークンだけを渡します。

### 3-3. ローカルで動作確認する

```bash
AUTH_MODE=none uv run garmin-mcp
```

MCPクライアント（例：MCP Inspector）で `http://localhost:8000/mcp` に接続し、すべてのツールが正常に返ることを確認します。レスポンスの大きさも確認しておきます（目安は数万文字以内）。

### 3-4. Fly.ioを準備する

```bash
brew install flyctl
fly auth login
fly apps create <APP_NAME>
fly volumes create garmin_data -a <APP_NAME> --region <REGION> --size 1
```

`fly.toml` の例：

```toml
app = "<APP_NAME>"
primary_region = "<REGION>"

[env]
  AUTH_MODE = "github"
  TZ_NAME = "Asia/Tokyo"
  GARMIN_TOKEN_PATH = "/data/garmin_tokens.json"

[[mounts]]
  source = "garmin_data"
  destination = "/data"

[http_service]
  internal_port = 8000
  force_https = true
  auto_stop_machines = "stop"
  auto_start_machines = true
  min_machines_running = 0

[[vm]]
  size = "shared-cpu-1x"
  memory = "512mb"
```

### 3-5. GitHub OAuth Appを作る

1. https://github.com/settings/applications/new を開く。
2. 次のように入力して「Register application」を押す。
   - Application name: `garmin-mcp`（任意）
   - Homepage URL: `https://<APP_NAME>.fly.dev`
   - Authorization callback URL: `https://<APP_NAME>.fly.dev/auth/callback`
3. Client IDを控える。
4. 「Generate a new client secret」を押し、Client Secretを控える。Secretは一度しか表示されません。

### 3-6. シークレットを登録する

Client Secretはチャットやメモに貼らず、自分のターミナルで直接登録します。

```bash
fly secrets set -a <APP_NAME> --stage \
  BASE_URL=https://<APP_NAME>.fly.dev \
  ALLOWED_GITHUB_LOGINS=<GITHUB_USER> \
  JWT_SIGNING_KEY=$(openssl rand -hex 32) \
  GARMIN_TOKENS="$(cat ~/.garmin-mcp/garmin_tokens.json)" \
  GITHUB_CLIENT_ID=<Client ID> \
  GITHUB_CLIENT_SECRET=<Client Secret>
```

### 3-7. デプロイする

```bash
fly deploy -a <APP_NAME> --ha=false
```

デプロイ後に、次を確認します。

```bash
# 認証なしのアクセスが401で拒否されること
curl -i https://<APP_NAME>.fly.dev/mcp

# ChatGPTが使うOAuthの設定情報が公開されていること
curl https://<APP_NAME>.fly.dev/.well-known/oauth-authorization-server

# 起動ログ
fly logs -a <APP_NAME>
```

Fly上からGarminのデータが取れることも確認します（例：`fly ssh console` でツールの処理を1回呼ぶ）。

### 3-8. ChatGPTに登録する

1. ChatGPTで **Settings → Apps & Connectors → Advanced settings → Developer mode** をオンにする。
2. **Connectors → Create** を開き、次のように入力する。
   - Name: `Garmin`
   - MCP Server URL: `https://<APP_NAME>.fly.dev/mcp`
   - Authentication: **OAuth**
3. 案内に従ってサーバーの同意画面とGitHubの認可画面を進め、`<GITHUB_USER>` で許可する。
4. 新しいチャットで「＋」→ Developer mode からGarminコネクタを有効にし、「昨日のランを分析して」「直近2週間の睡眠とHRVの傾向は？」などと聞く。

## 4. 運用

### トークンが失効したとき

```bash
uv run garmin-login                                                    # 手元で再ログイン
fly ssh console -a <APP_NAME> -C "rm /data/garmin_tokens.json"         # 古いトークンを削除
fly secrets set -a <APP_NAME> GARMIN_TOKENS="$(cat ~/.garmin-mcp/garmin_tokens.json)"
```

### Client Secretを入れ替えるとき

GitHubのOAuth Appページで新しいSecretを発行し、古いものを削除してから登録し直します。

```bash
fly secrets set -a <APP_NAME> GITHUB_CLIENT_SECRET=<新しい値>
```

### 費用と挙動

- 共有CPU・512MB・ボリューム1GBの構成で、使っていないあいだは自動で停止します。
- 停止中からの最初の呼び出しは、起動のため数秒遅れます。

## 5. 注意点

- **非公式API**: `garminconnect` はGarminの非公式APIを使うので、Garmin側の仕様変更で動かなくなることがあります。動かなくなったらライブラリを更新してください。
- **秘密情報の扱い**: Garminトークン、GitHub Client Secret、`JWT_SIGNING_KEY` はすべてFlyのシークレットに置き、Gitにはコミットしないでください（`.gitignore` に `.env` を入れておく）。
- **アクセス制限**: MCPエンドポイントは公開URLなので、`ALLOWED_GITHUB_LOGINS` を必ず設定してください。空のまま公開しないでください。
- **読み取り専用**: ツールは読み取りだけにしておくと、ChatGPTが誤ってデータを変更する心配がありません。

## 参考

- [python-garminconnect](https://github.com/cyberjunky/python-garminconnect)
- [garth docs（開発終了の告知）](https://garth.readthedocs.io/en/latest/)
- [FastMCP](https://gofastmcp.com/)
- [ChatGPT Developer mode](https://developers.openai.com/api/docs/guides/developer-mode)
- [Apps SDK Authentication](https://developers.openai.com/apps-sdk/build/auth)
- [Fly.io Docs](https://fly.io/docs/)
