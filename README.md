# おくら（okura-inventory-manager）

> 食材も日用品も、**お蔵入りさせない**。

台所の在庫係エージェント。構想は [docs/concept.md](docs/concept.md) を参照。

## 文書

| 文書 | 内容 |
|---|---|
| [docs/concept.md](docs/concept.md) | 構想・要件・設計原則・ロードマップ（正典） |
| [docs/evals.md](docs/evals.md) | エージェントの出荷前評価（Evals）の方針 |
| [docs/decisions/](docs/decisions/) | ADR（コードから読み取れない技術判断の記録、MADR 4.0.0 形式） |
| [CLAUDE.md](CLAUDE.md) | Claude Code 向けの規約とフックの説明 |

## 必要なもの

- [uv](https://docs.astral.sh/uv/) 0.13 系（Python 本体と依存はすべて uv が管理する。対応する版は `pyproject.toml` の `required-version` で固定）
- make（任意。`make help` でコマンド一覧）

## セットアップ

```sh
make setup        # = uv sync --locked && uv run pre-commit install
```

Python のバージョンは `.python-version`（3.14）で固定しており、未インストールなら uv が自動で取得する。

## よく使うコマンド

| コマンド | 内容 |
|---|---|
| `uv run okura` | CLI を実行 |
| `make fmt` | ruff による自動修正と整形 |
| `make lint` | lint と format のチェック |
| `make typecheck` | mypy（strict） |
| `make test` / `make cov` | テスト / カバレッジ付きテスト |
| `make audit` | 依存の脆弱性検査（`uv audit`） |
| `make check` | CI と同じチェックを一通り実行 |

依存の追加は `uv add <pkg>`（開発用は `uv add --dev <pkg>`）。`uv.lock` も必ずコミットする。

## 使い方（フェーズ0: CLI で手入力）

```sh
uv run okura add 豆腐 1 丁 --expires 2026-12-15 --location 冷蔵
uv run okura add 牛乳 1 本 --in-days 5           # 期限を「今日から N 日後」で指定
uv run okura add ゴミ袋 20 枚 --consumable       # 食材ではなく日用品として登録
uv run okura list                                # 期限の近い順（--food / --consumable で絞り込み）
uv run okura expiring --days 3                   # 期限が 3 日以内のもの（期限切れを含む）
uv run okura use 1 0.5                           # 使った分を減らす（数量を省くと使い切り）
uv run okura discard 1                           # 捨てた分を減らす（廃棄として別に記録）
uv run okura restock 3 10                        # 補充した分を足す
uv run okura adjust 2 4                          # 棚卸しで実物の数に合わせる
```

- 数量を変える操作はすべて `stock_events` に理由（consume / discard / restock / adjust）つきで残る
- DB は `~/.local/share/okura/okura.db`。環境変数 `OKURA_DB` か `--db` で変えられる
- 期限の判定は `Asia/Tokyo` の日付で行う。環境変数 `OKURA_TZ` で変えられる

## 使い方（フェーズ1: スマホで在庫を見る）

自宅 Mac で Web アプリを起動し、スマホのブラウザで開く。いまは閲覧だけで、登録や増減は CLI で行う。

```sh
export OKURA_WEB_TOKEN="$(openssl rand -base64 24)"   # 合言葉（16文字以上）。シェルの設定などに保存しておく
uv run okura serve                                   # http://127.0.0.1:8000/ で起動
```

スマホから開く方法は2つ。

- **Tailscale（おすすめ）**: Mac とスマホを同じ tailnet に入れ、Mac で `tailscale serve --bg 8000` を実行する。スマホからは `https://<Mac の名前>.<tailnet 名>.ts.net/` を開く。HTTPS になり、外出先からも見られる。Funnel（インターネットへの公開）は使わない
- **家の LAN だけ**: `uv run okura serve --host 0.0.0.0` で起動し、スマホから `http://<Mac の LAN の IP>:8000/` を開く。通信は暗号化されないので、家の Wi-Fi の中だけで使う

最初に開くとログイン画面が出るので、`OKURA_WEB_TOKEN` の合言葉を入れる。ログインは Cookie に 180 日残る。合言葉を変えると、すべての端末がログアウトになる。

- 一覧は期限の近い順で、「期限切れ」「3日以内」「それ以降」「期限なし」に分けて表示する。期限切れは赤、3日以内は黄色で目立たせる
- 上のタブで「食材」「日用品」に絞り込める
- ホーム画面に追加すると、アプリのように開ける（`/manifest.webmanifest`）
- 同じ内容を JSON で返す `/api/stock` もある（ログインが必要）

## CI/CD

| ワークフロー | トリガー | 内容 |
|---|---|---|
| `ci.yml` | main への push / PR | pre-commit 全フック（ruff・mypy・actionlint・zizmor ほか）、Ubuntu と macOS でのテスト、wheel のビルドとスモークテスト、`uv audit` |
| `release.yml` | `v*` タグの push | CI を通し、CI がビルドしてスモークテストした配布物をそのまま GitHub Release に添付（再ビルドしない） |

- ブランチ保護の必須チェックには `CI OK` ジョブだけを指定すればよい
- Dependabot が uv・GitHub Actions・pre-commit を毎週更新する
- 本番は自宅 Mac で動かす（外部公開しない）ため、PyPI への公開や自動デプロイはしない

### リリース手順

```sh
# 1. 作業ブランチでバージョンを上げて PR を出し、main にマージする
git switch -c release/next
uv version --bump minor   # pyproject.toml と uv.lock のバージョンを更新
git commit -am "Release v$(uv version --short)"
gh pr create --fill

# 2. マージ後、main の最新にタグを付けて push する（release.yml が起動する）
git switch main && git pull
git tag "v$(uv version --short)" && git push origin "v$(uv version --short)"
```

## ディレクトリ構成

```
src/okura/      アプリ本体（src レイアウト）
  db.py           SQLite の接続とスキーマ（PRAGMA user_version で版管理）
  inventory.py    在庫の登録・増減・一覧と期限判定
  clock.py        タイムゾーン付きの現在時刻
  cli.py          CLI
  view.py         在庫の見せ方（期限の区分と HTML）
  web.py          スマホ向けの Web アプリ（FastAPI）
  static/         CSS・アイコン・Web アプリマニフェスト
tests/          pytest
docs/           コンセプト・評価方針
docs/decisions/ ADR
.github/        CI/CD と Dependabot
.claude/        Claude Code の設定とフック（内容は CLAUDE.md）
```
