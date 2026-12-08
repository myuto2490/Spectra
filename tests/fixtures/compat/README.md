# 過去の版の保存形式（後方互換の fixtures）

過去のリリースが作るデータの形を、作り物のデータで残したもの。`tests/test_compat_fixtures.py` が、
これを今の版で開けて中身が変わらないことを毎回確かめる（方針は `docs/COMPATIBILITY.md`）。

実際の論文・利用者のデータ・個人情報は含めない。題名・著者・ノート・注釈はすべて作り物、PDF はスクリプトの中で描いた数ページのもの（PDF 自体は置かない）。

## 一覧

| フォルダ | 作った版 | 形の特徴 |
| --- | --- | --- |
| `pre-fulltext/` | v0.4.0 のタグ | ライブラリ・状態・同期の DB はどれも版 1（ノート・注釈の表あり）。設定の schema は 6 で、全文検索の設定（`fulltext_search`・`fulltext_translations`）がない |
| `fulltext-settings/` | v0.5.0 のタグ | 上と同じ DB の形に、全文検索の設定が加わったもの |

形が変わる版を出すときは、その直前の版で 1 つ足す（名前は版の番号でなく、形の特徴で付ける）。

## 中身

| ファイル | 内容 |
| --- | --- |
| `library.sql`・`state.sql` | 端末 A の `library.sqlite3`・`state.sqlite3` の SQL ダンプ（先頭に `PRAGMA user_version`） |
| `sync.sql` | 端末 A の `sync.sqlite3`（同期の記録）のダンプ |
| `sync/` | 2 台（端末 A・B、ID は `aaa…`・`bbb…`）で往復した同期フォルダの JSON（PDF は除く） |
| `translations.sql` | 訳文のキャッシュ（2 件） |
| `settings.json` | 既定と違う値にした設定（失われたら分かるように） |
| `expected.json` | 過去の版のコードで読み直した中身（ライブラリ・設定・キャッシュの名前空間）。テストはこれと比べる |

生成したときの一時フォルダの場所は `/compat` に置き換えてある。

## 作り方

```sh
git -C <リポジトリ> worktree add --detach ~/.spectra-dev/compat-<タグ> <タグ>
PYTHONPATH=~/.spectra-dev/compat-<タグ>/src python scripts/make_compat_fixture.py tests/fixtures/compat/<名前> --tag <タグ>
```

`PYTHONPATH` で過去の版の `src` を指す（`python -I` は `PYTHONPATH` を無視するので使わない。スクリプトは版が違うと止まる）。
Gemini の API は呼ばない。作り直すと注釈の ID などが変わるので、一度作ったものは作り直さない。
