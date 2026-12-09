# 同梱する C のライブラリのライセンス

配布物の `THIRD_PARTY_LICENSES.txt` は、`packaging/third_party_licenses.py` がビルドのときに作ります。
Python のパッケージと Python 本体のライセンスは、ビルドに使った環境から読みます。ここにあるのは、それらに
組み込まれた C のライブラリ（MuPDF・Python が含むもの）のライセンスの写しで、パッケージの情報からは読めないものです。

| ファイル | ライブラリ | 写した元 |
| --- | --- | --- |
| `FreeType.txt` | FreeType（FreeType License と GPL v2 の選択。Spectra は FreeType License を選ぶ） | Pillow の `LICENSE` の FREETYPE2 の節（FreeType の `LICENSE.TXT` と `docs/FTL.TXT`） |
| `HarfBuzz.txt` | HarfBuzz | HarfBuzz の `COPYING` |
| `libjpeg-turbo.txt` | libjpeg-turbo（IJG のライセンスを含む） | libjpeg-turbo の `LICENSE.md` |
| `LittleCMS.txt` | Little CMS | Little CMS の `LICENSE` |
| `OpenJPEG.txt` | OpenJPEG | OpenJPEG の `LICENSE` |
| `Brotli.txt` | Brotli | Brotli の `LICENSE` |
| `Tesseract.txt` | Tesseract OCR（Apache License 2.0） | Tesseract の `LICENSE` |
| `zlib.txt` | zlib | Pillow の `LICENSE` の ZLIB の節 |
| `OpenSSL.txt` | OpenSSL 3（Apache License 2.0） | OpenSSL の `LICENSE.txt` |
| `mpdecimal.txt` | mpdecimal（libmpdec） | mpdecimal の `COPYRIGHT.txt` |
| `XZ.txt` | XZ Utils（liblzma） | XZ Utils の `COPYING` |
| `LGPL-3.0.txt` | Qt・PySide6・shiboken6 が使う GNU LGPL v3 | FSF の配布する `COPYING.LESSER`（v3） |
| `GPL-3.0.txt` | LGPL v3 が参照する GNU GPL v3 | FSF の配布する `COPYING`（v3） |

Leptonica（MuPDF が含む）は、ライセンスの本文を手元に置かず、公式のページへの案内を載せています。
jbig2dec は GNU AGPL v3 で、Spectra の `LICENSE` と同じです。

同梱するライブラリが変わったら（PyMuPDF・PySide6・Python の更新など）、このフォルダと、
`third_party_licenses.py` の `NATIVE` を合わせてください。
