"""device.json の指紋の版（W7）: 新しい版の Spectra が書いた device.json で、端末 ID を作り直さない。"""

import hashlib
import json

from spectra.library.sync.device import (
    FINGERPRINT_VERSION,
    _raw_fingerprint,
    default_name,
    load_device,
)

A = "a" * 32


def test_device_file_records_the_fingerprint_version(tmp_path):
    """指紋に版を書く。"fingerprint" は以前と同じ書き方なので、版を付ける前の Spectra でも同じパソコンと分かる。"""
    path = tmp_path / "device.json"
    info = load_device(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["fingerprint_version"] == FINGERPRINT_VERSION == 1
    assert raw["fingerprint"] == hashlib.sha256(f"{info.id}|{_raw_fingerprint()}".encode()).hexdigest()


def test_unversioned_device_file_gets_the_version(tmp_path):
    """版のない（v0.5.2 までの）device.json は、同じ ID のまま版を書き足す。"""
    path = tmp_path / "device.json"
    load_device(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    del raw["fingerprint_version"]
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert load_device(path).id == raw["id"]
    assert json.loads(path.read_text(encoding="utf-8"))["fingerprint_version"] == 1


def test_newer_fingerprint_keeps_the_device_id_and_file(tmp_path):
    """知らない版の指紋は確かめられないので、別のパソコンとみなさず、ID をそのまま使い、ファイルも書き換えない。"""
    path = tmp_path / "device.json"
    body = {"id": A, "name": default_name(A), "fingerprint": "f" * 64, "fingerprint_version": 2, "fingerprint2": "x"}
    path.write_text(json.dumps(body), encoding="utf-8")
    before = path.read_bytes()
    assert load_device(path).id == A
    assert path.read_bytes() == before


def test_newer_file_with_matching_fingerprint_is_not_rewritten(tmp_path):
    """新しい版が書いた device.json は、今の書き方の指紋が合っていても、書き直して新しいキーを消さない。"""
    path = tmp_path / "device.json"
    load_device(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw.update(fingerprint_version=2, fingerprint2="x", name="Mac (new style)")
    path.write_text(json.dumps(raw), encoding="utf-8")
    before = path.read_bytes()
    assert load_device(path).id == raw["id"]
    assert path.read_bytes() == before


def test_unknown_fingerprint_of_the_current_version_still_makes_a_new_id(tmp_path):
    """今の版の指紋が合わない（別のパソコンからのコピー）なら、これまでどおり作り直す。"""
    path = tmp_path / "device.json"
    body = {"id": A, "name": default_name(A), "fingerprint": "f" * 64, "fingerprint_version": 1}
    path.write_text(json.dumps(body), encoding="utf-8")
    assert load_device(path).id != A
