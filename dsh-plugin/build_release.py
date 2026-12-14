"""Build a deterministic single-file DSH npm tarball from allowlisted inputs."""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile

here = Path(__file__).resolve().parent
repo = here.parent
assets = here / 'build-assets'
manifest = json.loads((here / 'package.json').read_bytes())
version = re.search(r'__version__ = "([^"]+)"', (repo / 'src/aimem/__init__.py').read_text(encoding="utf-8"))[1]
assert version == manifest['version']
files = {p: here / p for p in ('package.json', 'index.js', 'client.js', 'client.cjs', 'aimem-admin.js', 'aimem-llm-bridge.js', 'plugin_runtime.py', 'sync_receipt.py', 'mail_job.py', 'outlook-tree.ps1', 'embedding_runtime.py', 'cordis.patch.yml', 'icon.svg', 'README.md')}
assert files['client.js'].read_bytes() == files['client.cjs'].read_bytes(), 'client.js and client.cjs must match'
if (here / 'THIRD-PARTY.md').is_file():
    files['THIRD-PARTY.md'] = here / 'THIRD-PARTY.md'
files['LICENSE'] = repo / 'LICENSE'
for required_local in ('aimem-admin.js', 'aimem-llm-bridge.js'):
    assert files[required_local].is_file(), files[required_local]
index_src = (here / 'index.js').read_text(encoding='utf-8')
for imp in re.findall(r"""from\s+['"]\./([^'"]+)['"]""", index_src):
    assert imp in files, f'missing import target in package: {imp}'
for target, source in {'locale': here/'locale', 'src/aimem': repo/'src/aimem', 'vendor': assets/'site-packages', 'embed/bin': assets/'local-embed/bin', 'embed': assets/'local-embed/models', 'licenses': assets/'licenses'}.items():
    assert source.is_dir(), source
    for p in source.rglob('*'):
        relative = p.relative_to(source)
        if not p.is_file() or p.suffix in ('.pyc', '.pyo', '.sqlite', '.db') or '__pycache__' in relative.parts:
            continue
        if target == 'src/aimem' and (relative.parts[0] == 'tests' or p.suffix != '.py'):
            continue
        if target == 'vendor' and relative.parts[0].lower() in {'scripts', 'bin', 'share'}:
            continue
        files[f'{target}/{relative.as_posix()}'] = p
mcp_versions = [name.split('/')[1] for name in files if re.fullmatch(r'vendor/mcp-[^/]+\.dist-info/METADATA', name)]
if len(mcp_versions) != 1 or not re.fullmatch(r'mcp-1\.(?:2[89]|[3-9]\d|\d{3,})\.\d+\.dist-info', mcp_versions[0]):
    raise ValueError("Build requires exactly one vendored mcp>=1.28,<2")
files['licenses/python-lock.txt'] = assets/'requirements-win-amd64-py312.lock'
for required in ('vendor/mcp/__init__.py', 'embed/bin/llama-server.exe', 'embed/bge-small-zh-v1.5-q8_0.gguf', 'licenses/PROVENANCE.md'):
    assert required in files, required
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--out-dir', type=Path, default=repo / 'dist')
out = parser.parse_args().out_dir.resolve() / f'aimem-memory-{version}-win-x64.tgz'
out.parent.mkdir(exist_ok=True)
def _patch_jieba_warnings(relative: str, data: bytes) -> bytes:
    if relative == 'vendor/jieba/__init__.py':
        text = data.decode('utf-8')
        text = text.replace('re.compile("([\\u4E00-\\u9FD5a-zA-Z0-9+#&\\._%-]+)", re.U)', 're.compile(r"([\\u4E00-\\u9FD5a-zA-Z0-9+#&._%-]+)", re.U)')
        text = text.replace('re.compile("(\\r\\n|\\s)", re.U)', 're.compile(r"(\\r\\n|\\s)", re.U)')
        return text.encode('utf-8')
    if relative == 'vendor/jieba/finalseg/__init__.py':
        text = data.decode('utf-8')
        text = text.replace('re.compile("([\\u4E00-\\u9FD5]+)")', 're.compile(r"([\\u4E00-\\u9FD5]+)")')
        return text.encode('utf-8')
    return data


with out.open('wb') as raw, gzip.GzipFile(filename='', fileobj=raw, mode='wb', mtime=0, compresslevel=6) as gz, tarfile.open(fileobj=gz, mode='w') as tar:
    for relative, path in sorted(files.items()):
        data = _patch_jieba_warnings(relative, path.read_bytes())
        info = tarfile.TarInfo('package/' + relative)
        info.mode = 0o644
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
print(out, out.stat().st_size, len(files), hashlib.sha256(out.read_bytes()).hexdigest())