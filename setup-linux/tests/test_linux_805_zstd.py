# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.5 for Linux: Setup unpacks Ollama's Linux download, a .tar.zst, itself (pmsetup/downloads.py).

Archives made here, shaped like Ollama's (bin/ollama and lib/ollama with its library links). Needs a Zstandard
module: the zstandard package (in the built Linux Setup) or Python 3.14's own compression.zstd; skipped without.
This file imports nothing but Setup's download code, so it also runs on a Python without Qt.
"""
import io
import os
import sys
import tarfile

import pytest

from pmsetup.downloads import ZSTD_MAGIC, extract_archive, is_zstd
from pmsetup.system import SetupError


def compress(raw, *, window_log=None):
    """Zstandard data; with window_log, a stream whose frame asks for that window (as a long-window packer makes)."""
    try:
        from compression import zstd
    except ImportError:
        zstd = None
    if zstd is not None:
        if window_log is None:
            return zstd.compress(raw)
        packer = zstd.ZstdCompressor(options={zstd.CompressionParameter.window_log: window_log})
        return packer.compress(raw, zstd.ZstdCompressor.CONTINUE) + packer.flush(zstd.ZstdCompressor.FLUSH_FRAME)
    try:
        import zstandard
    except ImportError:
        pytest.skip('no Zstandard module in this Python (the built Linux Setup carries zstandard)')
    if window_log is None:
        return zstandard.ZstdCompressor().compress(raw)
    params = zstandard.ZstdCompressionParameters.from_level(3, window_log=window_log)
    packer = zstandard.ZstdCompressor(compression_params=params).compressobj()
    return packer.compress(raw) + packer.flush()


def tar(entries):
    """entries: (name, kind, payload, mode) with kind 'file', 'dir' or 'link' (payload: the link's target)."""
    body = io.BytesIO()
    with tarfile.open(fileobj=body, mode='w', format=tarfile.PAX_FORMAT) as packed:
        for name, kind, payload, mode in entries:
            info = tarfile.TarInfo(name)
            info.mode = mode
            if kind == 'dir':
                info.type = tarfile.DIRTYPE
                packed.addfile(info)
            elif kind == 'link':
                info.type = tarfile.SYMTYPE
                info.linkname = payload
                packed.addfile(info)
            else:
                info.size = len(payload)
                packed.addfile(info, io.BytesIO(payload))
    return body.getvalue()


OLLAMA_LIKE = [('bin', 'dir', None, 0o755),
               ('bin/ollama', 'file', b'\x7fELF ollama\n', 0o755),
               ('lib', 'dir', None, 0o755),
               ('lib/ollama', 'dir', None, 0o755),
               ('lib/ollama/libggml-base.so', 'file', b'ggml' * 100, 0o644),
               ('lib/ollama/libcudart.so.12.8.90', 'file', b'cudart' * 50, 0o644),
               ('lib/ollama/libcudart.so.12', 'link', 'libcudart.so.12.8.90', 0o777)]


def archive(tmp_path, entries, **options):
    path = tmp_path / 'ollama-linux-amd64.tar.zst'
    path.write_bytes(compress(tar(entries), **options))
    return path


@pytest.mark.skipif(os.name == 'nt', reason='Linux file modes and links')
def test_ollama_like_archive_unpacks_with_its_run_bit_and_links(tmp_path):
    source = archive(tmp_path, OLLAMA_LIKE)
    assert is_zstd(source) and source.read_bytes()[:4] == ZSTD_MAGIC
    target = tmp_path / 'ollama/0.35.1'
    extract_archive(source, target)
    program = target / 'bin/ollama'
    assert program.read_bytes() == b'\x7fELF ollama\n' and os.access(program, os.X_OK)
    link = target / 'lib/ollama/libcudart.so.12'
    assert link.is_symlink() and os.readlink(link) == 'libcudart.so.12.8.90' and link.read_bytes() == b'cudart' * 50
    assert sorted(p.name for p in target.rglob('ollama') if p.is_file()) == ['ollama'], 'engine.py finds the program'


def test_a_long_window_archive_still_opens(tmp_path):
    source = archive(tmp_path, OLLAMA_LIKE[:2], window_log=28)       # beyond Zstandard's default limit of 2**27
    extract_archive(source, tmp_path / 'out')
    assert (tmp_path / 'out/bin/ollama').read_bytes() == b'\x7fELF ollama\n'


@pytest.mark.parametrize('entries', [
    [('../outside', 'file', b'x', 0o644)],
    [('lib', 'dir', None, 0o755), ('lib/evil', 'link', '/etc/passwd', 0o777)],
    [('lib', 'dir', None, 0o755), ('lib/evil', 'link', '../../outside', 0o777)],
], ids=['parent', 'absolute-link', 'link-out'])
def test_unsafe_entries_stop_it_and_leave_nothing(tmp_path, entries):
    source = archive(tmp_path, [('ok.txt', 'file', b'fine', 0o644), *entries])
    target = tmp_path / 'out'
    with pytest.raises((tarfile.FilterError, SetupError, OSError)):
        extract_archive(source, target)
    assert not target.exists(), 'the new folder goes when anything is wrong'
    assert not (tmp_path / 'outside').exists() and not (tmp_path.parent / 'outside').exists()


def test_an_absolute_name_lands_inside_the_folder(tmp_path):
    source = archive(tmp_path, [('/pm-805-absolute/outside', 'file', b'x', 0o644)])
    extract_archive(source, tmp_path / 'out')                          # the "data" filter drops the leading /
    assert (tmp_path / 'out/pm-805-absolute/outside').read_bytes() == b'x'
    assert not os.path.exists('/pm-805-absolute')


def test_the_size_limit_holds(tmp_path):
    source = archive(tmp_path, [('a.bin', 'file', b'a' * 600, 0o644), ('b.bin', 'file', b'b' * 600, 0o644)])
    with pytest.raises(SetupError) as raised:
        extract_archive(source, tmp_path / 'out', max_bytes=1000)
    assert raised.value.code == 'ARCHIVE_TOO_LARGE' and not (tmp_path / 'out').exists()


def test_without_a_zstandard_module_it_says_so(tmp_path, monkeypatch):
    source = tmp_path / 'ollama-linux-arm64.tar.zst'
    source.write_bytes(ZSTD_MAGIC + b'\x00' * 64)
    monkeypatch.setitem(sys.modules, 'zstandard', None)
    monkeypatch.setitem(sys.modules, 'compression', None)
    monkeypatch.setitem(sys.modules, 'compression.zstd', None)
    with pytest.raises(SetupError) as raised:
        extract_archive(source, tmp_path / 'out')
    assert raised.value.code == 'ARCHIVE_FORMAT' and not (tmp_path / 'out').exists()


def test_gzip_archives_still_take_the_old_way(tmp_path):
    import gzip
    source = tmp_path / 'ollama-darwin.tgz'
    source.write_bytes(gzip.compress(tar(OLLAMA_LIKE[:2])))
    assert not is_zstd(source)
    extract_archive(source, tmp_path / 'out')
    assert (tmp_path / 'out/bin/ollama').is_file()
