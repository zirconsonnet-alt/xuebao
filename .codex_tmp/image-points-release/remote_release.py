import datetime
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path('/home/bylou/xuebao')
META = Path('/tmp/xuebao-image-points-metadata.json')

def run(args, *, timeout=120):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    print(result.stdout[-10000:], flush=True)
    if result.returncode:
        print(result.stderr[-5000:], flush=True)
        raise RuntimeError('operation failed: ' + args[0])
    return result.stdout

mode = sys.argv[1]
if mode == 'build':
    files = json.loads(Path('/tmp/xuebao-image-points-files.json').read_text())
    stage = Path(tempfile.mkdtemp(prefix='xuebao-image-points-'))
    release = 'image-points-' + datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    current = json.loads(subprocess.check_output(['docker', 'inspect', 'xuebao-bot']))[0]
    old_image = current['Image']
    backup = ROOT/'backups'/release
    backup.mkdir(parents=True)
    for name in files:
        target = ROOT/name
        if target.exists():
            saved = backup/name
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, saved)
    with tarfile.open('/tmp/xuebao-image-points-source.tar.gz') as archive:
        assert set(archive.getnames()) == set(files)
        assert all(not item.issym() and not item.islnk() for item in archive.getmembers())
        archive.extractall(stage)
    base = 'xuebao-bot:base-' + release
    image = 'xuebao-bot:' + release
    run(['docker', 'tag', old_image, base])
    (stage/'Dockerfile').write_text('FROM '+base+'\nCOPY src/ /app/src/\n')
    run(['docker', 'build', '-t', image, str(stage)], timeout=180)
    metadata = dict(release=release, stage=str(stage), backup=str(backup), old_image=old_image, image=image, files=files, hashes={name:hashlib.sha256((stage/name).read_bytes()).hexdigest() for name in files})
    META.write_text(json.dumps(metadata, indent=2))
    (backup/'metadata.json').write_text(META.read_text())
    print('BUILD_READY', release, flush=True)
elif mode == 'preflight':
    metadata = json.loads(META.read_text())
    current = json.loads(subprocess.check_output(['docker', 'inspect', 'xuebao-bot']))[0]
    name = metadata['release']+'-preflight'
    args = ['docker', 'run', '--rm', '--name', name, '--network', 'xuebao_default', '--tmpfs', '/app/data', '--tmpfs', '/app/cache', '-v', str(ROOT/'config')+':/app/config:ro', '-v', '/tmp/xuebao-image-points-preflight.py:/tmp/preflight.py:ro', '-w', '/app']
    for value in current['Config']['Env']:
        args.extend(['-e', value])
    args.extend(['-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'PYTHONUNBUFFERED=1', '-e', 'PYTHONPATH=/app', metadata['image'], 'python', '-B', '/tmp/preflight.py'])
    try:
        output = run(args, timeout=180)
        assert 'PREFLIGHT_PASSED' in output
        metadata['preflight_passed'] = True
        META.write_text(json.dumps(metadata, indent=2))
    finally:
        subprocess.run(['docker', 'rm', '-f', name], capture_output=True)
elif mode == 'deploy':
    metadata = json.loads(META.read_text())
    assert metadata.get('preflight_passed')
    current = json.loads(subprocess.check_output(['docker', 'inspect', 'xuebao-bot']))[0]
    assert current['Image'] == metadata['old_image'], 'production changed during preflight'
    stage = Path(metadata['stage'])
    # 源文件和镜像都仅包含本轮指定文件；运行中的生产账本不做修改。
    for name in metadata['files']:
        destination = ROOT/name
        assert hashlib.sha256((stage/name).read_bytes()).hexdigest() == metadata['hashes'][name]
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(stage/name, destination)
    run(['docker', 'tag', metadata['image'], 'xuebao-bot:latest'])
    run(['docker', 'compose', '-f', str(ROOT/'docker-compose.yml'), 'up', '-d', '--no-build', '--no-deps', '--force-recreate', 'bot'], timeout=180)
    metadata['deployed_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    META.write_text(json.dumps(metadata, indent=2))
    print('DEPLOYED', metadata['release'], flush=True)
elif mode == 'health':
    code = 'import urllib.request,json; d=json.load(urllib.request.urlopen("http://127.0.0.1:8787/api/healthcheck",timeout=20)); print(json.dumps({k:d[k] for k in ("status","ready","checks") if k in d},ensure_ascii=False))'
    run(['docker', 'exec', 'xuebao-ops-panel', 'python', '-c', code], timeout=35)
    metadata = json.loads(META.read_text())
    current = json.loads(subprocess.check_output(['docker', 'inspect', 'xuebao-bot']))[0]
    image_id = subprocess.check_output(['docker', 'image', 'inspect', metadata['image'], '--format', '{{.Id}}'], text=True).strip()
    assert current['Image'] == image_id
    assert all(hashlib.sha256((ROOT/name).read_bytes()).hexdigest() == value for name,value in metadata['hashes'].items())
    print('DEPLOYED_IMAGE_AND_SOURCE_HASHES_OK', image_id, flush=True)
