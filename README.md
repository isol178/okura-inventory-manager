# おくら（okura-inventory-manager）

> 食材も日用品も、**お蔵入りさせない**。

台所の在庫係エージェント。構想は [docs/concept.md](docs/concept.md) を参照。

## 必要なもの

- [uv](https://docs.astral.sh/uv/)（Python 本体と依存はすべて uv が管理する）
- make（任意。`make help` でコマンド一覧）

## セットアップ

```sh
make setup        # = uv sync && uv run pre-commit install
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

## CI/CD

| ワークフロー | トリガー | 内容 |
|---|---|---|
| `ci.yml` | main への push / PR | pre-commit 全フック（ruff・mypy・actionlint・zizmor ほか）、Ubuntu と macOS でのテスト、wheel のビルドとスモークテスト、`uv audit` |
| `release.yml` | `v*` タグの push | CI を通してからビルドし、GitHub Release に成果物を添付 |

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
tests/          pytest
docs/           コンセプト・設計文書
.github/        CI/CD と Dependabot
.claude/        Claude Code の設定とフック（内容は CLAUDE.md）
```
