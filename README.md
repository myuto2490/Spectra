<p align="center">
  <img src="docs/images/icon.png" width="128" alt="Spectra のアイコン">
</p>

<h1 align="center">Spectra</h1>

<p align="center">
  論文を、そのままのレイアウトで日本語に。
</p>

<p align="center">
  <a href="https://github.com/myuto2490/Spectra/releases/latest"><img alt="最新リリース" src="https://img.shields.io/github/v/release/myuto2490/Spectra?include_prereleases&label=%E6%9C%80%E6%96%B0%E7%89%88"></a>
  <a href="https://github.com/myuto2490/Spectra/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/myuto2490/Spectra/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="ライセンス: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-blue"></a>
  <img alt="対応 OS" src="https://img.shields.io/badge/OS-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey">
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/screenshot-library-dark.png">
    <img src="docs/images/screenshot-library-light.png" width="960" alt="Spectra のライブラリ画面。左にコレクション、中央に論文の一覧（お気に入りのスター・タイトル・著者・年・翻訳の状態）、右に選んだ論文の書誌情報が並んでいる。検索欄に語を入れ、本文に一致した箇所の抜粋がタイトルの下に出ている">
  </picture>
</p>

Spectra は、英語の論文や教科書の PDF を **PDF のまま** 日本語に翻訳するデスクトップアプリです。
本文・見出し・キャプションだけを日本語に置き換え、図・表・数式・ページ構成は元の論文のまま残します。
読んだ論文はライブラリに集まり、タイトル・著者・雑誌名などの書誌情報で整理して、いつでも原文と訳文を並べて読み返せます。
翻訳には Google の Gemini API を使い、無料枠で利用できます。

## 特長

- **論文ライブラリ** — PDF をドロップするだけで、タイトル・著者・年・雑誌名を PDF から読み取ってライブラリに登録します（PDF に DOI・arXiv ID があれば、Crossref / arXiv に照会して正確な書誌情報を取得します）。検索（タイトル・著者に加えて、論文の本文・訳文・メモも）・並べ替え・お気に入り（一覧のスター）・コレクションで整理でき、翻訳した論文は開くだけで原文と訳文をすぐに読めます。BibTeX のコピーと、BibTeX（`.bib`）・RIS（`.ris`。Mendeley・Zotero・EndNote などで読み込めます）のファイルへの書き出し（引用キーの重複は自動で区別）にも対応しています。設定の「詳細」で保存先を選べば、ライブラリが変わるたびに `.bib` を自動で書き直すこともできます（LaTeX の文献ファイルをいつも最新に保てます。既定はオフ）。
- **複数のパソコンでライブラリを同期（任意）** — Google Drive・Dropbox・OneDrive・iCloud Drive・Syncthing などの同期フォルダを選ぶと、ご自身のほかのパソコンでも同じライブラリ（原文・訳文・書誌情報・コレクション）を読めます。初期状態では無効です。
- **マーカーとコメント** — 原文の文字を選んで、マーカー（5 色）・下線・コメントを付けられます。ページ上に付箋も置けます。右のパネルの「注釈」タブに一覧が並び、クリックするとその場所に移ります。同期していればほかのパソコンでも読めて、PDF出力にも含められます（ライブラリの PDF 自体は書き換えません）。
- **読みやすい読書画面とノート** — 原文と訳文を並べて、ページ番号の表示とページ指定、50〜400% のズーム、PDF 内の検索、文字のコピー、ページの一覧と目次を使えます。右のパネルの「ノート」に論文ごとのメモを書けて、同期していればほかのパソコンでも読めます。
- **レイアウトを崩さない** — ページ番号も図の位置もそのまま。図の中の文字、表、独立した数式、著者・所属、参考文献は自動で見分けて原文のまま残します。数式・記号・プログラムのコードのフォントは、名前だけでなく、文書の中で組んでいる文字や文字の幅からも見分けるので、見慣れない名前のフォントで組んだ論文でも崩れにくくしています。TeX で組んだ書籍の章も、目次・索引・ページ上部の柱（ランニングヘッダ）は訳さず、記号表（Nomenclature）は項目ごとに訳します。翻訳後には、図表や翻訳対象外の文字が変わっていないことを自動で検査します。
- **数式は元の見た目のまま** — 段落の中の数式（変数、上付き・下付き、分数とその横線など）は翻訳から保護し、元の論文の字形のまま、訳文の自然な位置に配置します。独立した数式（別の行の式と式番号）は訳さず、そのまま残します。
- **読みやすい日本語の組版** — 日本語の字形の Noto Sans JP を同梱。禁則処理、和欧間の空き、両端揃え、字下げに対応し、段組みや段落の太字も原文どおりに再現します。明朝体（Noto Serif JP）も選べます。
- **論文向けの翻訳** — 学術論文の文体（である調 / です・ます調）で、専門用語や手法名、定型の見出し（Abstract → 概要 など）を適切に訳します。
- **3 つの形式で書き出し** — 翻訳のみ / 原文と左右に並べた対訳 / ページごとに交互の対訳。翻訳し直さずに、何度でも別の形式で書き出せます。
- **無料枠を大切に** — 翻訳した段落はキャッシュされ、同じ論文を訳し直しても無料枠を消費しません。API キーを複数登録すると、1 日の上限に達したときに次のキーへ自動で切り替えます。混雑や上限で止まったときは、別のモデルに自動で切り替えて続きを翻訳します。
- **新しい版のお知らせ** — 新しい版が公開されると、アプリの上の帯でお知らせします（自動では入れ替えません）。起動時に 1 日 1 回まで確認し、設定でオフにできます。

<p align="center">
  <img src="docs/images/before-after.png" alt="左が原文、右が翻訳後。図・数式・著者名はそのままで、本文と見出しだけが日本語になっている">
  <br>
  <sub>左：原文　右：Spectra で翻訳した PDF（このリポジトリのために作成したデモ論文）</sub>
</p>

## ダウンロード

[Releases](https://github.com/myuto2490/Spectra/releases/latest) から、お使いの OS のファイルをダウンロードしてください。

| OS | ファイル | 使い方 |
| --- | --- | --- |
| macOS（Apple シリコン） | `Spectra-x.y.z-macOS-arm64.dmg` | 開いて `Spectra` を「アプリケーション」へドラッグ |
| Windows 10 / 11 | `Spectra-x.y.z-Windows-x64.zip` | 展開して `Spectra.exe` を実行 |
| Linux（x86_64、glibc 2.35 以上。Ubuntu 22.04 以降など） | `Spectra-x.y.z-Linux-x86_64.tar.gz` | 展開して `Spectra/Spectra` を実行 |

Intel 搭載の Mac では、[ソースから実行](#開発)してください。

### ダウンロードしたファイルを確かめる

各リリースには、ファイルの SHA-256 を並べた `SHA256SUMS.txt` があります。ダウンロードしたファイルと同じフォルダに置いて、次のように確かめられます（ファイルが途中で壊れていないか、リリースのものと同じかが分かります）。

- **macOS**：ターミナルで `shasum -a 256 -c SHA256SUMS.txt --ignore-missing` を実行し、ファイル名のあとに `OK` と出れば一致しています
- **Linux**：`sha256sum -c SHA256SUMS.txt --ignore-missing`（または macOS と同じ `shasum` のコマンド）を実行し、`OK` と出れば一致しています
- **Windows**：PowerShell で `(Get-FileHash .\Spectra-x.y.z-Windows-x64.zip -Algorithm SHA256).Hash` を実行し、表示された値が `SHA256SUMS.txt` の同じファイル名の行の値と同じか比べます（大文字・小文字の違いは気にしなくてかまいません）

> [!NOTE]
> 配布版はコード署名をしていない場合があります（設定方法は [docs/CODE_SIGNING.md](docs/CODE_SIGNING.md)）。初回起動時に警告が表示された場合は、上の手順でファイルを確かめてから、次のように開いてください。
>
> - **macOS 15（Sequoia）以降**：一度開こうとして警告を閉じ、「システム設定」→「プライバシーとセキュリティ」の下のほうにある「Spectra」の「このまま開く」を押し、もう一度「このまま開く」を押してパスワードを入れます
> - **macOS 14 以前**：アプリを右クリック（Control + クリック）→「開く」→「開く」
> - **Windows**：「Windows によって PC が保護されました」→「詳細情報」→「実行」

## 使い方

1. **API キーを設定する** — 初回は ⚙（設定）→「翻訳エンジン」で Gemini API キーを貼り付け、「接続を確認」を押します（取得方法は[下記](#api-キーの取得)）。
2. **論文を追加する** — ウィンドウに PDF（複数のファイルやフォルダも可）をドラッグ＆ドロップするか、「論文を追加」を押します。PDF はライブラリにコピーされ、書誌情報が自動で登録されます。1 本だけ追加したときは、そのまま読書画面で開きます。
3. **翻訳する** — 読書画面で「翻訳」を押すと、原文と訳文が並んで表示されます。スクロールとズームは左右で連動します。ライブラリで複数の論文を選んで「翻訳キューに追加」すると、1 本ずつ順にバックグラウンドで翻訳します（翻訳中もほかの論文を読めます）。
4. **読み返す・PDF出力** — 翻訳した論文はライブラリに保存され、ダブルクリックするとすぐに原文と訳文を読めます。「PDF出力」を押すと、形式を選んで PDF を保存できます。

<p align="center">
  <img src="docs/images/screenshot-export.png" width="560" alt="PDF出力の形式を 3 枚のカードから選ぶ画面。下に「注釈を含める」のスイッチがある">
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/screenshot-reader-dark.png">
    <img src="docs/images/screenshot-reader-light.png" width="960" alt="読書画面。左にページの一覧、中央に原文と訳文のページが並び、原文にマーカーと付箋、訳文の余白に同じ色の帯がある。右のパネルはノートのタブ">
  </picture>
</p>

読書画面の右のパネルは、「論文の詳細」「AI翻訳の詳細」「ノート」「注釈」のタブに分かれています。「AI翻訳の詳細」では、モデル、文体（である調 / です・ます調）、翻訳するページの範囲、キャプション・脚注・参考文献を訳すかどうかを変えられます。「ノート」には論文ごとのメモを書けます（入力をやめると自動で保存します）。

読書画面の下の帯には、今のページ（ページ番号の欄と「/ 全ページ数」）と倍率が出ます。ページ番号の欄（⌘J）に番号を入れるか、‹ › を押すと、ページを移動します。倍率は 50〜400% のメニュー、「幅に合わせる」「ページ全体に合わせる」から選べ、⌘（Ctrl）+スクロールやピンチでも変えられます。⌘F で、見えている側（原文・訳文）の PDF の中を検索できます。⌥⌘T で、左にページの一覧（サムネイル）と目次（しおり）を出せます。論文ごとの倍率とページの位置は、次に開いたときに戻ります。

### マーカーとコメント

読書画面で原文の文字を選ぶと、すぐ上に小さな帯が出ます。色（5 色）を選ぶとマーカー、下線のボタンで下線、コメントのボタンでコメント付きのマーカーになります（右クリックのメニューや、ツールバーのマーカーの道具、⌃⌘H / ⌃⌘N / ⌃⌘U でも付けられます）。ページ上の何もないところを右クリックして「付箋を付ける」と、付箋を置けます。印をクリックすると、色の変更・コメントの編集・削除ができます（削除のあと 5 秒間は「元に戻す」を選べます）。

- 注釈は、原文に付けます。訳文の表示では、同じ高さの左の余白に、同じ色の細い帯で示します。
- 右のパネルの「注釈」タブで、色やコメントの有無で絞り込めます。クリックすると、その場所に移ります。
- PDF出力のダイアログの「注釈を含める」（既定でオン）で、出力の PDF に標準の PDF 注釈として書き込みます。ライブラリの PDF 自体は書き換えません。
- 同期していれば、ほかのパソコンにも届きます。同じ注釈のコメントを 2 台で同時に変えたときは、両方の内容を残して連結します。

### ライブラリ

- 左のサイドバーで「すべての論文 / 最近追加した論文 / お気に入り / 翻訳済み / 未翻訳」とコレクションを切り替えられます（「翻訳済み」には、一部だけ訳した論文も含みます）。論文の行をコレクションへドラッグすると、そのコレクションに加わります。
- 一覧の左端のスターを押すと、お気に入りに追加・外すができます（お気に入りでない論文は枠だけのスター、お気に入りは塗りつぶしたスター）。⌘D / Ctrl+D でも切り替えられます。
- 上の検索欄で、タイトル・著者・雑誌名・年・DOI に加えて、論文の本文（原文と訳文）、ノート、注釈のコメントからも探せます。空白で区切った語は、すべてを含む論文を探します。書誌情報に一致した論文、メモに一致した論文、本文に一致した論文（一致したページの多い順）の順に並び、本文やメモだけで一致した論文は、タイトルの下に「本文に一致」「メモに一致」と一致した箇所の抜粋が出ます（右のパネルには、原文か訳文か・ページも出ます）。列の見出しを押すと、その列で並べ替えられます。
- 本文の検索には、PDF から文字を取り出して作る索引を使います。索引はこのパソコンの中にだけ作り（論文を追加・翻訳したあと、裏で少しずつ作ります）、同期せず、外部にも送りません。索引を作っている間は、サイドバーの下に進み具合が出ます（「中止」で止められます）。文字のない PDF（スキャン）や、パスワードのかかった PDF は、本文では探せません。⚙ →「詳細」→「本文検索」で、オン・オフ、訳文を含めるか、索引の作り直し・削除ができます。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/screenshot-settings-dark.png">
    <img src="docs/images/screenshot-settings-light.png" width="560" alt="設定の「詳細」タブの本文検索の欄。「本文も検索する」「訳文も索引にする」のスイッチと、索引の件数・大きさ、「作り直す」「削除…」のボタンがある">
  </picture>
</p>

- 一覧の「翻訳」の列には、状態を「✓ 翻訳済み」「◐ 一部」「⟳ 翻訳中 42%」「… 待機中」「⚠ 失敗」のように記号と文字で表示します。「◐ 一部」は、ページの範囲を絞って訳したとき、または訳せなかった段落が残ったときの表示です。もう一度翻訳すると、残りの段落だけを送ります（訳し終えた段落はキャッシュから使います）。
- 「◐ 一部」の論文を右クリックして「翻訳を完了としてマーク」を選ぶと、訳文 PDF を変えずに「✓ 翻訳済み」にできます。手動で変更したことは「AI翻訳の詳細」に表示されます。「翻訳の自動判定に戻す」で解除できます。どちらの操作も「AI翻訳の詳細」から行えます。手動の印はこのパソコンだけに保存し、訳文が入れ替わると解除します。
- 右の詳細パネルで書誌情報と翻訳の状態を確認できます。「情報を編集…」で直した項目は、書誌情報を取得し直しても上書きされません。
- 書誌情報は、PDF に書かれた DOI・arXiv ID から Crossref / arXiv に照会して自動で取得します。送るのは DOI・arXiv ID だけで、本文やファイルは送りません。取得しない場合は ⚙ →「詳細」でオフにできます（PDF から読み取れた情報だけで整理します）。
- ⚙ →「同期」で同期フォルダを選ぶと、ライブラリを複数のパソコンで同期できます（初期状態では無効）。Spectra 自身は通信せず、フォルダの同期は各サービスのアプリが行います。Gemini の API キー・設定・翻訳キャッシュは同期しないので、別のパソコンでも翻訳するときは、そのパソコンで API キーを設定します。購読契約で入手した論文など、共有が認められていないものがあるときは、同期フォルダをほかの人と共有しないでください。
- ライブラリから削除すると、論文はゴミ箱に移ります。30 日以内ならサイドバーの「ゴミ箱」から戻せ、30 日たつとライブラリ内のコピーと訳文が完全に削除されます。追加した元のファイルはそのまま残ります。
- 「ライブラリ」→「重複の候補を探す…」で、同じ論文が 2 本以上入っていないかを調べられます。同じ DOI・arXiv ID の論文と、題名（記号や大文字・小文字の違いは無視）と年が同じ論文を、グループごとに一覧にします（別の DOI・arXiv ID を持つ論文どうしは束ねず、題名と年だけの一致はそう示します）。残す論文を選んで「統合…」を押すと、ほかの論文のノート・コレクション・お気に入りと、空いている書誌情報の項目（DOI・arXiv ID でつながる論文からだけ。題名と年だけの一致の論文からは、書誌情報は移しません）を残す論文に移し、ほかの論文はゴミ箱に入れます（30 日以内なら戻せます）。マーカーとコメントは、PDF の上の位置を移せない（プレプリントと出版版では中身が違う）ので、「p.3 〔黄〕『引用』— コメント」のような文にしてノートの末尾に足します。訳文と元の注釈は、ゴミ箱に入る論文に残ります。

<p align="center">
  <img src="docs/images/screenshot-trash-light.png" width="960" alt="ゴミ箱の画面。削除した論文が「削除した日」とともに並び、右のパネルに「ゴミ箱から戻す」と「完全に削除…」のボタンがある">
</p>

### キーボードショートカット

| 操作 | macOS | Windows / Linux |
| --- | --- | --- |
| 論文を追加 | ⌘O | Ctrl+O |
| 選んだ論文を開く | ↩ | Enter |
| ライブラリを検索 | ⌘F | Ctrl+F |
| ライブラリに戻る | ⌘[ / ⌘W | Ctrl+[ / Ctrl+W |
| お気に入りに追加 / 外す | ⌘D | Ctrl+D |
| 書誌情報を編集 | ⌘I | Ctrl+I |
| BibTeX をコピー | ⇧⌘C | Ctrl+Shift+C |
| 書誌情報を書き出す（.bib / .ris ファイル） | ⇧⌘E | Ctrl+Shift+E |
| 新しいコレクション | ⇧⌘N | Ctrl+Shift+N |
| ライブラリから削除（一覧を選んでいるとき） | ⌘⌫ | Ctrl+Backspace / Delete |
| 翻訳を開始（ライブラリでは選んだ論文） | ⌘↩ | Ctrl+Enter |
| PDF出力 | ⌘S | Ctrl+S |
| 原文 / 対訳 / 翻訳 の表示 | ⌘1 / ⌘2 / ⌘3 | Ctrl+1 / 2 / 3 |
| 拡大 / 縮小 / 幅に合わせる / ページ全体に合わせる | ⌘+ / ⌘− / ⌘0 / ⌘9 | Ctrl++ / Ctrl+− / Ctrl+0 / Ctrl+9 |
| 次のページ / 前のページ | ⌘↓ / ⌘↑ | Ctrl+↓ / Ctrl+↑ |
| PDF 内を検索（読書画面） | ⌘F | Ctrl+F |
| 次の一致 / 前の一致 | ⌘G / ⇧⌘G | Ctrl+G / Ctrl+Shift+G |
| ページを指定して移動 | ⌘J | Ctrl+J |
| ページの一覧と目次を表示 / 隠す | ⌥⌘T | Ctrl+Alt+T |
| マーカーを付ける / コメント付きで付ける / 下線を付ける（文字を選んで） | ⌃⌘H / ⌃⌘N / ⌃⌘U | Ctrl+Alt+H / N / U |
| サイドバー / 右のパネルを表示 / 隠す | ⌥⌘S / ⌥⌘I | Ctrl+Alt+S / Ctrl+Alt+I |
| 設定 | ⌘, | Ctrl+, |
| 翻訳をキャンセル | Esc | Esc |

## アップデート

新しい版が公開されると、アプリの上の帯でお知らせします（起動時に 1 日に 1 回まで確認します。⚙ →「詳細」でオフにできます）。アップデートするまで、起動のたびにお知らせします（「この版を通知しない」を選んだ版は、次の版が出るまでお知らせしません）。自動では入れ替えないので、帯の「ダウンロード」から [Releases](https://github.com/myuto2490/Spectra/releases/latest) を開き、お使いの OS のファイルで入れ替えてください。

- **macOS**：dmg を開き、`Spectra` を「アプリケーション」へドラッグして上書きします（起動中なら先に終了します）。
- **Windows / Linux**：展開したフォルダを、古いフォルダと入れ替えます。

設定とライブラリはアプリとは別の場所に保存されるので、入れ替えてもそのまま使えます。メジャーバージョン（版の番号の最初の数）が同じあいだは、以前の版で作ったライブラリ・設定・同期フォルダを、新しい版で必ず開けます。ライブラリの形式を更新するときは、その前にデータベースを 1 世代バックアップします。

新しい版で使ったデータを古い版で開いたときは、何も書き込まずに止まり、更新をお願いする案内を出します（設定だけは、古い版でも開き、古い版の知らない項目を消さずに残します）。同期しているパソコンの一部だけが新しい版のときも、古い版のパソコンはほかのパソコンのデータを壊さず、同期の形式が新しくなっていれば同期を一時停止して更新を案内します。同期を使っているときは、すべてのパソコンをできるだけ同じ時期に更新してください。詳しい約束と、困ったときの対応は [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) を参照してください。

## API キーの取得

1. [Google AI Studio の API キーのページ](https://aistudio.google.com/apikey) を開き、Google アカウントでログインします（初回は利用規約に同意します）。
2. 「API キーを作成」を押し、表示されたキー（`AIza` で始まる文字列）をコピーします。
3. Spectra の ⚙（設定）→「翻訳エンジン」に貼り付け、「接続を確認」を押します。

キーは macOS キーチェーン / Windows 資格情報マネージャー / Linux のキーリングに保存され、Gemini API への通信以外には使われません。

### 複数のキーを使う

⚙ →「翻訳エンジン」のキーの一覧で、キーを追加できます（名前を付け、↑↓で使う順番を変えられます）。「上限に達したら次のキーに切り替える」をオンにしておくと、1 日の無料枠の上限に達したときに、一覧の次のキーで翻訳を続けます（翻訳中に、切り替えたことをお知らせします）。すべてのキーが上限に達したときは、翌日（太平洋時間の 0 時）まで待つか、別のモデルに切り替わります。キーの中身は設定ファイルには書かず、OS の資格情報ストアにだけ保存します。

### モデル

| モデル | 特長 |
| --- | --- |
| Gemini 3.5 Flash-Lite（既定） | 速く、無料枠の回数にも余裕があります |
| Gemini 3.1 Flash-Lite | 最も軽く、混雑時の代わりに向いています |
| Gemini 3.5 Flash | 訳文の自然さを少し重視する場合に |
| Gemini 3.6 Flash / 3.7 Flash | 専門用語の多い論文や、長く複雑な文の多い論文に |
| Gemini 3.8 Flash | 最高品質。ただし混雑しやすく、無料枠をすぐに使い切ることがあるため非推奨 |

> [!IMPORTANT]
>
> - 無料枠では、送信した文章が Google の製品改善に使われる場合があります（[Gemini API の利用規約](https://ai.google.dev/gemini-api/terms)）。未公開の原稿など機密性の高い文書を翻訳する場合はご注意ください。
> - 無料枠には 1 分あたり・1 日あたりの回数の上限があります。上限は [AI Studio](https://aistudio.google.com/) で確認できます。1 日の上限に達した場合は、翻訳できた段落だけで PDF を作成でき、残りは翌日にキャッシュの続きから翻訳できます。

## 仕組み

Spectra は PDF を作り直すのではなく、**元の PDF の本文の文字だけを訳文に置き換えます**。

1. **解析** — 文字ごとのフォント・大きさ・位置から、本文・見出し・キャプション・脚注を判別します。図・表・数式・著者情報などは「翻訳しない領域」として除外します。迷ったときは訳さないのが基本方針です。
2. **保護** — 段落の中の数式や引用番号は目印に置き換えて翻訳に送り、訳文の中の自然な位置に戻します。
3. **翻訳** — キャッシュにない段落だけを、論文翻訳用の指示とともに Gemini API へまとめて送ります。
4. **組版** — 日本語の組版規則に従って、訳文を元の段落の枠に流し込みます。収まらない場合は文字を少しずつ小さくし、枠からはみ出したり、ほかの段落と重なったりすることはありません。
5. **置き換え** — 原文の文字だけを消し（画像・図形・背景はそのまま）、訳文と、元の見た目のままの数式を配置します。フォントは使った文字だけを埋め込むので、ファイルサイズは元とほぼ同じです。
6. **検査** — 翻訳の前後を比べ、図形・画像・翻訳対象外の文字が失われていないこと、図表の見た目が変わっていないことを確かめます。

翻訳のたびに、図表や翻訳対象外の文字が変わっていないことを自動で検査します（⚙ →「詳細」の「レイアウトを検査する」。既定でオン）。設計の詳細は [docs/DESIGN.md](docs/DESIGN.md) を参照してください。

## よくある質問

<details>
<summary>スキャンした論文（画像だけの PDF）も翻訳できますか？</summary>

できません。文字を選択・コピーできる PDF が対象です。スキャン PDF は、先に OCR ソフトで文字情報を付けてから開いてください。
</details>

<details>
<summary>論文の内容はどこかに送信されますか？</summary>

翻訳する本文が Google の Gemini API にのみ送信されます。無料枠での送信データの扱いは、上の「重要」の項目を確認してください。

書誌情報を取得するため、PDF に書かれた DOI を [Crossref](https://www.crossref.org/)、arXiv ID を [arXiv](https://arxiv.org/) に送って書誌情報を受け取ります（タイトルや本文、ファイルは送りません。⚙ →「詳細」でオフにできます）。新しい版のお知らせのため、既定では起動時に、GitHub（api.github.com）に最新の版の番号を 1 日に 1 回まで問い合わせます（ライブラリや設定、使っている版の番号は送りません。⚙ →「詳細」でオフにできます）。Spectra 自体は利用状況などのデータを一切送信しません。本文検索の索引は、このパソコンの中だけに置き（持ち主だけが読めるファイル）、送信も同期もしません。

ライブラリの同期を有効にした場合は、PDF・訳文・書誌情報を、選んだフォルダに保存します。Spectra 自身は通信せず、そのフォルダを同期するサービス（Google Drive など）がアップロードします。同期は初期状態では無効です。
</details>

<details>
<summary>ライブラリの PDF はどこに保存されますか？</summary>

追加した PDF はライブラリのフォルダにコピーされ、訳文と一緒に保存されます（⚙ →「詳細」→「フォルダ」の「ライブラリ」から開けます）。元のファイルを移動・削除しても、ライブラリの論文はそのまま読めます。

macOS と Linux では、ライブラリ・翻訳キャッシュ・バックアップ・ログなど Spectra が保存するファイルを、持ち主だけが読み書きできる権限で作ります（以前の版で作ったものも、起動のときに直します）。詳しくは [SECURITY.md](SECURITY.md) の「このパソコンに保存するもの」を参照してください。
</details>

<details>
<summary>ほかのパソコンでもライブラリを読むには？（同期の始め方）</summary>

<p align="center">
  <img src="docs/images/screenshot-sync-light.png" width="480" alt="設定の「同期」タブ。見つかった同期フォルダ（Google Drive）の「このフォルダを使う」ボタンと、「ほかのフォルダを選択…」がある">
</p>

1. Google Drive・Dropbox・OneDrive・iCloud Drive などのアプリを、両方のパソコンにインストールして同じアカウントでサインインします。
2. どちらのパソコンでも、⚙ →「同期」（論文が 1 本もないときは、ライブラリの「別のパソコンのライブラリを同期…」からも開けます）を開き、同期フォルダの候補の「このフォルダを使う」を押します。見つからなければ「ほかのフォルダを選択…」でフォルダを選びます。表示される説明を読んで「同期を始める」を押すと、始まります。
3. 2 台目では、同じフォルダを選ぶと、1 台目のライブラリが現れます。論文を開くと、原文と訳文が手元に取得されます。取得中の論文は、「取得が終わると翻訳できます」と表示され、終わってから読んだり翻訳したりできます。同期した訳文を読むだけなら、2 台目で API キーを設定する必要はありません（翻訳するときは、そのパソコンで API キーを設定します）。

オフラインでも読みたい場合は、同期アプリでこのフォルダを「オフラインで使用可能」（Dropbox なら「ローカルに保存」など）にしてください。手元の容量を空けたいときは、論文を右クリックして「このパソコンのコピーを削除（クラウドには残す）」を選ぶと、そのパソコンのファイルだけを消せます（同期先には残ります）。ほかのパソコンにしかない論文は、右クリックの「このパソコンに保存」で手元に取得できます。

同期は初期状態では無効です。ほかのパソコンに表示されるこのパソコンの名前は、⚙ →「同期」の「このパソコンの名前」で変えられます（既定は「Mac（1a2b）」のような名前で、ホスト名は使いません）。いつでも ⚙ →「同期」の「接続を解除…」でやめられ、このパソコンのライブラリも同期先のデータもそのまま残ります。初めて同期する前のライブラリは自動でバックアップされ、必要なら「同期前の状態に戻す…」で戻せます。
</details>

<details>
<summary>Linux でも同期できますか？</summary>

できます。Spectra は同期フォルダを使うので、フォルダを同期できるものなら何でも使えます。Google 公式の Drive アプリは Linux にないため、Dropbox・[Syncthing](https://syncthing.net/)・[rclone](https://rclone.org/) などで作った同期フォルダを、⚙ →「同期」で選んでください。
</details>

<details>
<summary>同期フォルダはほかの人と共有してもよいですか？</summary>

共有しないでください。購読契約で入手した論文は、個人の複数のパソコンで使うことは認められていても、共有フォルダに置くことは認められていないことがあります。未公開の原稿や査読中の論文を含む場合も、所属先の規則を確認してください。同期フォルダの中身は Spectra では暗号化しません。必要なら各サービスの機能を使ってください。
</details>

<details>
<summary>削除した論文は戻せますか？</summary>

ライブラリから削除した論文は、同期の有無にかかわらずゴミ箱に入ります。30 日以内ならサイドバーの「ゴミ箱」から戻せ、30 日たつと完全に削除されます。同期しているときは、ほかのパソコンでもゴミ箱に入り、どのパソコンで戻しても、すべてのパソコンで戻ります。
</details>

<details>
<summary>英語のまま残っている段落があります</summary>

次のものは、意図して原文のまま残します。

- 図の中の文字（軸の数字・凡例・矢印つきのラベルなど）と、表の中身。表と図のキャプションは訳します。
- 独立した数式、プログラムのコード、著者・所属（機関リポジトリの表紙の著者の並びと引用の書式を含む）、目次・索引、ページ上部の柱。
- 図・表・数式と重なっていて、置き換えると元の図表や数式を傷つけるおそれがある段落。
- 訳文が元の枠に収まらない、またはほかの文字と重なる段落（翻訳の終わりに、理由ごとに件数と該当ページを表示します）。
- 翻訳エンジンが何度送り直しても英語のまま返した段落（ライブラリでは「◐ 一部」と表示します）。英語のまま返った段落は、最後に「必ず日本語に訳す」という指示を足して 1 回だけ送り直します。それでも残ったときは、翻訳の終わりに「本文の N 段落が、訳されずに原文のまま残っています（ほかに、見出しや図表の語などの短い語句 M 個）。」と、該当するページ番号をお知らせします。記号・固有名詞・参考文献の項目など、英語のままで差し支えないものだけが残ったときは、お知らせしません。もう一度翻訳すると、残った段落だけを小さく分けて送り直すので、繰り返すと訳せる段落が増えていきます。

また、参考文献は既定では訳しません（右のパネルの「参考文献」をオンにすると訳します）。
</details>

<details>
<summary>訳文の文字が小さくなっている段落があります</summary>

訳文が元の枠に収まらない場合、レイアウトを守るために自動で文字を小さくしています。文字の大きさは、元の論文の組版に合わせて自動で決まります。
</details>

## コマンドラインでの利用

アプリと同じ処理をコマンドラインからも実行できます（Python 3.10 以上）。

```sh
pip install git+https://github.com/myuto2490/Spectra.git

spectra key set gemini                      # API キーを保存（入力は表示されません）
spectra key set gemini --label 研究室       # 名前を付けて、2 本目以降のキーを追加
spectra key status                          # 登録したキーと、今日の上限の状況
spectra estimate paper.pdf                  # 翻訳する文字数の見積もり（API は使いません）
spectra translate paper.pdf                 # paper_ja.pdf を作成
spectra translate paper.pdf --mode side-by-side --pages 1-8 --model gemini-3.6-flash
spectra library add papers/*.pdf  # ライブラリに追加（DOI / arXiv ID で書誌情報を照会。--no-lookup で照会しない）
spectra library list                        # ライブラリの論文の一覧
spectra --help
```

環境変数 `GEMINI_API_KEY` が設定されていれば、それを優先して使います。

## 開発

```sh
git clone https://github.com/myuto2490/Spectra.git
cd Spectra
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

python -m spectra          # アプリを起動
pytest                     # テスト（ネットワーク不要）
ruff check src tests       # 静的解析
```

- `SPECTRA_DEV=1` を設定すると、API を使わずに組版だけを確認できる「擬似翻訳」エンジンが選べます。
- ブランチ運用・コミットの書き方・リリース手順は [CONTRIBUTING.md](CONTRIBUTING.md) を参照してください。
- 変更履歴は [CHANGELOG.md](CHANGELOG.md) にあります。

## ライセンス

Spectra は [GNU Affero General Public License v3.0](LICENSE)（AGPL-3.0-or-later）で配布するフリーソフトウェアです。

主な依存ソフトウェア：[PyMuPDF](https://github.com/pymupdf/PyMuPDF)（AGPL-3.0）、[Qt for Python / PySide6](https://www.qt.io/qt-for-python)（LGPL-3.0）、[fontTools](https://github.com/fonttools/fonttools)（MIT）。
同梱の Noto Sans JP と、任意でダウンロードできる Noto Serif JP は SIL Open Font License 1.1 です（ライセンス文は [src/spectra/assets/fonts/OFL.txt](src/spectra/assets/fonts/OFL.txt)）。

配布版には、Spectra のライセンス（`LICENSE.txt`）と、同梱している他のソフトウェアのライセンスの全文（`THIRD_PARTY_LICENSES.txt`）を入れています。アプリの「Spectra について」から開けます。

Google および Gemini は Google LLC の商標です。Spectra は Google とは関係のない個人開発のソフトウェアです。

---

<details>
<summary>English</summary>

**Spectra** is a free, open-source desktop app (Windows, macOS, Linux) that translates academic PDFs from English into Japanese **while keeping the original layout intact**. Only the running text, headings, captions and footnotes of papers and textbooks are replaced; figures, tables, display equations, author information and references stay untouched. Inline math is kept with its original glyphs and placed naturally inside the Japanese text, which is typeset with proper Japanese line breaking in the bundled Noto Sans JP font. Translation uses the Google Gemini API free tier; translations are cached to save quota, and every result is checked automatically to make sure figures and untranslated text have not changed. Export as translation only, side-by-side, or interleaved. Papers are collected in a reference-manager style library: bibliographic details are read from the PDF and looked up on Crossref / arXiv by DOI or arXiv ID only (this can be turned off in the settings), and can be searched (including the full text of originals and translations, notes and annotation comments, using a local index that never leaves your computer), sorted, starred, grouped into collections and copied as BibTeX or exported as BibTeX / RIS files (optionally, a `.bib` file of your choice is rewritten automatically whenever the library changes; off by default); the library can optionally be kept in sync across your own computers through a sync folder you choose (Google Drive, Dropbox, OneDrive, iCloud Drive, Syncthing and so on; off by default, and Spectra itself does not upload anything); a partial translation can be marked complete on this computer and reset to its automatic status without changing the PDF. Translated papers reopen instantly with the original and translation side by side, and several papers can be queued for background translation. The reader shows the current page (n / N), supports page jumps, zoom from 50 to 400 %, search inside the PDF, a page thumbnail and outline pane, and per-paper notes. You can add highlights (five colours), underlines, comments and sticky notes to the original text, list them in the side panel, and optionally include them as standard PDF annotations when exporting. Several Gemini API keys can be registered, and Spectra switches to the next key when one reaches its daily free-tier limit. A notice tells you when a new version is released (on by default: checked on startup at most once a day against api.github.com, and can be turned off in the settings); nothing is installed automatically. Text inside figures and the contents of tables, as well as tables of contents, indexes and running headers in books, are intentionally left in English. Licensed under AGPL-3.0.
</details>
