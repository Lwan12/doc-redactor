import sys
from pathlib import Path

import pytesseract

from doc_redactor.tesseract_cmd import configure_tesseract, find_tesseract


def test_env_is_preferred(monkeypatch, tmp_path: Path):
    binary = tmp_path / "from-env"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("TESSERACT_CMD", str(binary))
    monkeypatch.setattr("doc_redactor.tesseract_cmd.shutil.which", lambda _name: "/usr/bin/tesseract")
    assert find_tesseract() == str(binary)


def test_exe_dir_beats_meipass_and_path(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("TESSERACT_CMD", raising=False)
    app_dir = tmp_path / "app"
    bundled = app_dir / "tesseract"
    bundled.mkdir(parents=True)
    exe_copy = bundled / "tesseract.exe"
    exe_copy.write_text("exe", encoding="utf-8")
    meipass = tmp_path / "meipass"
    (meipass / "tesseract").mkdir(parents=True)
    (meipass / "tesseract" / "tesseract.exe").write_text("mei", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(app_dir / "doc-redactor.exe"))
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr("doc_redactor.tesseract_cmd.shutil.which", lambda _name: "/usr/bin/tesseract")
    assert find_tesseract() == str(exe_copy)


def test_meipass_then_path(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("TESSERACT_CMD", raising=False)
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    meipass = tmp_path / "meipass"
    binary = meipass / "tesseract" / "tesseract"
    binary.parent.mkdir(parents=True)
    binary.write_text("mei", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(app_dir / "doc-redactor"))
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr("doc_redactor.tesseract_cmd.shutil.which", lambda _name: None)
    assert find_tesseract() == str(binary)

    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.setattr("doc_redactor.tesseract_cmd.shutil.which", lambda _name: "/opt/tesseract")
    assert find_tesseract() == "/opt/tesseract"


def test_configure_sets_sibling_tessdata(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("TESSDATA_PREFIX", raising=False)
    folder = tmp_path / "tesseract"
    folder.mkdir()
    binary = folder / "tesseract"
    binary.write_text("x", encoding="utf-8")
    (folder / "tessdata").mkdir()
    monkeypatch.setenv("TESSERACT_CMD", str(binary))
    monkeypatch.setattr(
        pytesseract.pytesseract,
        "tesseract_cmd",
        pytesseract.pytesseract.tesseract_cmd,
        raising=False,
    )
    assert configure_tesseract() == str(binary)
    assert Path(pytesseract.pytesseract.tesseract_cmd) == binary
    import os

    if sys.platform == "win32":
        assert "TESSDATA_PREFIX" not in os.environ
        kwargs = pytesseract.pytesseract.subprocess_args()
        assert kwargs["cwd"] == str(folder)
        assert kwargs["env"]["TESSDATA_PREFIX"] == "tessdata"
    else:
        assert os.environ["TESSDATA_PREFIX"] == str(folder / "tessdata")


def test_resolve_tessdata_dir_prefers_complete_languages(monkeypatch, tmp_path: Path):
    from doc_redactor.tesseract_cmd import _resolve_tessdata_dir

    monkeypatch.delenv("TESSDATA_PREFIX", raising=False)
    # Earlier sibling has only eng; later share/tessdata has both chi_sim and eng.
    bin_dir = tmp_path / "usr" / "bin"
    bin_dir.mkdir(parents=True)
    binary = bin_dir / "tesseract"
    binary.write_text("x", encoding="utf-8")
    partial = bin_dir / "tessdata"
    partial.mkdir()
    (partial / "eng.traineddata").write_bytes(b"e")
    complete = tmp_path / "usr" / "share" / "tessdata"
    complete.mkdir(parents=True)
    (complete / "eng.traineddata").write_bytes(b"e")
    (complete / "chi_sim.traineddata").write_bytes(b"c")

    assert _resolve_tessdata_dir(str(binary), "chi_sim+eng") == complete
    assert _resolve_tessdata_dir(str(binary), "eng") == partial


def test_ocr_ignores_embedded_image_dpi(monkeypatch, tmp_path: Path):
    import pytesseract
    from PIL import Image

    from doc_redactor import tesseract_cmd as tc

    plain = Image.new("RGB", (40, 20), "white")
    with_dpi = Image.new("RGB", (40, 20), "white")
    with_dpi.info["dpi"] = (96.012, 96.012)
    assert tc._prepare_image_bytes(plain) == tc._prepare_image_bytes(with_dpi)
    assert len(tc._prepare_image_bytes(with_dpi)) == 4

    td = tmp_path / "tessdata"
    td.mkdir()
    (td / "eng.traineddata").write_bytes(b"e")
    fake_bin = tmp_path / "tesseract"
    fake_bin.write_text("x", encoding="utf-8")

    calls: list[str] = []

    class _FakeLib:
        def TessBaseAPISetPageSegMode(self, *_a):
            calls.append("psm")

        def TessBaseAPISetVariable(self, *_a):
            calls.append("var")

        def TessBaseAPISetImage(self, *_a):
            calls.append("set_image")

        def TessBaseAPISetSourceResolution(self, *_a):
            calls.append("set_res")

        def TessBaseAPIGetTsvText(self, *_a):
            calls.append("tsv")
            return 0

        def TessBaseAPIClear(self, *_a):
            calls.append("clear")

    class _FakeHandle:
        ptr = 1
        whitelist = ""

    monkeypatch.setattr(tc, "_is_pytesseract_monkeypatched", lambda _m: False)
    monkeypatch.setattr(tc, "find_tesseract", lambda: str(fake_bin))
    monkeypatch.setattr(tc, "_resolve_tessdata_dir", lambda _c, _l="": td)
    monkeypatch.setattr(tc, "_load_libtesseract", lambda _c: _FakeLib())
    monkeypatch.setattr(tc, "_get_thread_api", lambda *_a: _FakeHandle())
    monkeypatch.setattr(pytesseract, "image_to_data", lambda *_a, **_kw: {"text": []})

    assert tc.ocr_image_to_data(with_dpi, lang="eng") == {"text": []}
    assert "set_image" in calls
    assert "set_res" not in calls
