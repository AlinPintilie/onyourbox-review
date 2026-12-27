"""Prepare the macOS DMG, signed Tauri update and static GitHub update manifest."""
import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

app = Path(__file__).resolve().parents[1]
config = json.loads((app / 'src-tauri/tauri.conf.json').read_text())
version = config['version']
for value in [
    json.loads((app / 'package.json').read_text())['version'],
    tomllib.loads((app / 'src-tauri/Cargo.toml').read_text())['package']['version'],
    tomllib.loads((app.parent / 'engine/pyproject.toml').read_text())['project']['version'],
]:
    if value != version:
        raise SystemExit('Version mismatch across packages')
bundle = app / 'src-tauri/target/release/bundle'
out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
[dmg] = (bundle / 'dmg').glob(f'*_{version}_aarch64.dmg')
[archive] = (bundle / 'macos').glob('*.app.tar.gz')
[desktop] = (bundle / 'macos').glob('*.app')
subprocess.run(['codesign', '--verify', '--deep', '--strict', desktop], check=True)
subprocess.run(['hdiutil', 'verify', dmg], check=True)
signature = Path(str(archive) + '.sig').read_text().strip()
comment = base64.b64decode(signature).decode().splitlines()[2]
if f'version:{version}' not in comment.split('trusted comment: ')[-1].split('\t'):
    raise SystemExit('The signed version must match the release')
name = 'OnYourBox-Paper-Review'
files = {
    f'{name}_{version}_aarch64.dmg': dmg,
    f'{name}.app.tar.gz': archive,
    f'{name}.app.tar.gz.sig': Path(str(archive) + '.sig'),
}
for filename, source in files.items():
    shutil.copyfile(source, out / filename)
base = f'https://github.com/AlinPintilie/onyourbox-review/releases/download/v{version}'
manifest = dict(version=version, platforms={'darwin-aarch64': dict(
    url=f'{base}/{name}.app.tar.gz', signature=signature)})
(out / 'latest.json').write_text(json.dumps(manifest, indent=2) + '\n')
with (out / 'SHA256SUMS.txt').open('w') as sums:
    for filename in [*files, 'latest.json']:
        digest = hashlib.sha256((out / filename).read_bytes()).hexdigest()
        sums.write(f'{digest}  {filename}\n')
