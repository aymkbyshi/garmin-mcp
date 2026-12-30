# garmin-mcp

ChatGPT（開発者モード）などの MCP クライアントから、自分の Garmin Connect のデータを**読み取り専用**で使うための MCP サーバー。

- Garmin 側は非公式ライブラリ [python-garminconnect](https://github.com/cyberjunky/python-garminconnect) を使う。Garmin が仕様を変えると動かなくなることがある（2026年3月に一度ログインできなくなった）。
- ChatGPT 側の認証は GitHub OAuth（FastMCP の `GitHubProvider`）。ツールを呼べるのは `ALLOWED_GITHUB_LOGINS` に書いた GitHub ユーザーだけ。

## ツール

| ツール | 内容 |
|---|---|
| `get_profile` | 名前・単位系・タイムゾーン・サーバー側の今日の日付 |
| `get_daily_summary` | 1日分の歩数・カロリー・心拍・ストレス・Body Battery |
| `list_activities` / `get_recent_activities` | アクティビティ一覧（要約） |
| `get_activity` | 1件のアクティビティの詳細＋スプリット＋心拍ゾーン |
| `get_sleep` / `get_hrv` / `get_stress` / `get_heart_rate` | 1日分の各指標 |
| `get_body_battery` | 期間の Body Battery |
| `get_training_status` | トレーニングステータス・負荷・VO2max・トレーニングレディネス |
| `get_race_predictions` | 5K〜フルマラソンの予測タイム |
| `get_body_composition` | 体重・体脂肪など |
| `get_daily_trends` | 期間の安静時心拍・睡眠スコア・ストレス・Body Battery・歩数（週次の振り返り向け） |

長い時系列データは、レスポンスを小さく保つため既定で省略する。必要なときは `include_timeseries=true` を渡す。期間指定は最大92日。

## 1. Garmin にログインしてトークンを作る（手元の Mac で1回だけ）

```bash
uv sync
uv run garmin-login        # メール・パスワード・（設定していれば）MFAコードを入力
```

トークンは `~/.garmin-mcp/garmin_tokens.json`（パーミッション 0600）に保存される。パスワードはサーバーに置かない。
Garmin の SSO ログインはデータセンターの IP からだと Cloudflare に弾かれることがあるので、ログインは必ず手元で行う。サーバーはこのトークンをリフレッシュしながら使い続ける。

## 2. GitHub OAuth App を作る

GitHub → Settings → Developer settings → OAuth Apps → New OAuth App

- Homepage URL: `https://<app>.fly.dev`
- Authorization callback URL: `https://<app>.fly.dev/auth/callback`

Client ID と、発行した Client Secret を控えておく。

## 3. Fly.io にデプロイ

```bash
brew install flyctl && fly auth login
# fly.toml の app 名を書き換えてから:
fly launch --no-deploy --copy-config
fly volumes create garmin_data --region nrt --size 1

fly secrets set \
  BASE_URL=https://<app>.fly.dev \
  GITHUB_CLIENT_ID=... \
  GITHUB_CLIENT_SECRET=... \
  ALLOWED_GITHUB_LOGINS=<your-github-username> \
  JWT_SIGNING_KEY=$(openssl rand -hex 32) \
  GARMIN_TOKENS="$(cat ~/.garmin-mcp/garmin_tokens.json)"

fly deploy
```

`GARMIN_TOKENS` は初回起動時に `/data/garmin_tokens.json` に書き出す。それ以降は、ボリューム上のファイルをローテーションしながら使う。
トークンが失効したら、手元で `garmin-login` をやり直し、`fly ssh console -C "rm /data/garmin_tokens.json"` で古いファイルを消してから `GARMIN_TOKENS` を再設定する。

## 4. ChatGPT に登録

1. ChatGPT → Settings → Apps & Connectors → Advanced settings → **Developer mode** をオン
2. Connectors → Create
   - MCP Server URL: `https://<app>.fly.dev/mcp`
   - Authentication: **OAuth**
3. GitHub のログイン画面が出るので許可する
4. チャットで「開発者モード」からこのコネクタを有効にして、「先週のランニングを振り返って」などと聞く

## ローカルで動かす

```bash
AUTH_MODE=none uv run garmin-mcp      # http://localhost:8000/mcp （認証なし。外部に公開しないこと）
npx @modelcontextprotocol/inspector   # 動作確認用
```

## セキュリティ

- Garmin のトークンは、アカウントへのフルアクセス権と同じ扱い。Fly の secrets とボリュームの中だけに置く。
- `AUTH_MODE=none` で公開 URL に出さない。
- ツールはすべて読み取り専用（`readOnlyHint`）。書き込み系の API は実装していない。
