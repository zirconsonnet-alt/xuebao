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
META = Path('/tmp/xuebao-message-reference-metadata.json')
PREFIX = '/tmp/xuebao-message-reference-'


def run(args, timeout=120):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    print(result.stdout[-8000:], flush=True)
    if result.returncode:
        print(result.stderr[-3000:], flush=True)
        raise RuntimeError('operation failed: ' + args[0])
    return result.stdout


def current():
    return json.loads(subprocess.check_output(['docker', 'inspect', 'xuebao-bot']))[0]


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


mode = sys.argv[1]
if mode == 'build':
    manifest = json.loads(Path(PREFIX+'manifest.json').read_text())
    files = json.loads(Path(PREFIX+'files.json').read_text())
    assert set(files) == set(manifest['hashes'])
    assert all(file_hash(ROOT/name) == manifest['originals'][name] for name in files), 'Host source changed since packaging'
    deployed = current()
    release = 'message-reference-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d%H%M%S')
    stage = Path(tempfile.mkdtemp(prefix=release+'-'))
    backup = ROOT/'backups'/release
    backup.mkdir(parents=True)
    for name in files:
        if (ROOT/name).exists():
            saved = backup/name
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT/name, saved)
    with tarfile.open(PREFIX+'source.tar.gz') as archive:
        assert set(archive.getnames()) == set(files)
        assert all(not item.issym() and not item.islnk() and item.isfile() for item in archive.getmembers())
        archive.extractall(stage)
    assert all(file_hash(stage/name) == manifest['hashes'][name] for name in files)
    base = 'xuebao-bot:base-' + release
    image = 'xuebao-bot:' + release
    run(['docker', 'tag', deployed['Image'], base])
    (stage/'Dockerfile').write_text('FROM '+base+'\nCOPY src/ /app/src/\n')
    run(['docker', 'build', '-t', image, str(stage)], timeout=180)
    metadata = dict(release=release, stage=str(stage), backup=str(backup), old_image=deployed['Image'], image=image,
                    files=files, hashes=manifest['hashes'], originals=manifest['originals'])
    META.write_text(json.dumps(metadata, indent=2))
    (backup/'metadata.json').write_text(META.read_text())
    print('BUILD_READY', release, flush=True)
elif mode == 'preflight':
    metadata = json.loads(META.read_text())
    deployed = current()
    name = metadata['release']+'-preflight'
    args = ['docker', 'run', '--rm', '--name', name, '--network', 'xuebao_default',
            '--tmpfs', '/app/data', '--tmpfs', '/app/cache',
            '-v', str(ROOT/'config')+':/app/config:ro',
            '-v', PREFIX+'preflight.py:/tmp/preflight.py:ro',
            '-v', PREFIX+'tests.py:/tmp/reference_tests.py:ro', '-w', '/app']
    for value in deployed['Config']['Env']:
        args.extend(['-e', value])
    args.extend(['-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'PYTHONUNBUFFERED=1', '-e', 'PYTHONPATH=/app',
                 metadata['image'], 'python', '-B', '/tmp/preflight.py'])
    try:
        output = run(args, timeout=240)
        assert 'MESSAGE_REFERENCE_PREFLIGHT_PASSED' in output
        metadata['preflight_passed'] = True
        META.write_text(json.dumps(metadata, indent=2))
    finally:
        subprocess.run(['docker', 'rm', '-f', name], capture_output=True)
elif mode == 'deploy':
    metadata = json.loads(META.read_text())
    assert metadata.get('preflight_passed')
    assert current()['Image'] == metadata['old_image'], 'Production image changed; rebase release'
    assert all(file_hash(ROOT/name) == metadata['originals'][name] for name in metadata['files']), 'Production source changed; rebase release'
    stage = Path(metadata['stage'])
    for name in metadata['files']:
        assert file_hash(stage/name) == metadata['hashes'][name]
    for name in metadata['files']:
        target = ROOT/name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(stage/name, target)
    run(['docker', 'tag', metadata['image'], 'xuebao-bot:latest'])
    run(['docker', 'compose', '-f', str(ROOT/'docker-compose.yml'), 'up', '-d', '--no-build', '--no-deps', '--force-recreate', 'bot'], timeout=120)
    metadata['deployed_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    META.write_text(json.dumps(metadata, indent=2))
    print('DEPLOYED', metadata['release'], flush=True)
elif mode == 'health':
    metadata = json.loads(META.read_text())
    deployed = current()
    image_id = subprocess.check_output(['docker', 'image', 'inspect', metadata['image'], '--format', '{{.Id}}'], text=True).strip()
    assert deployed['Image'] == image_id and deployed['State']['Running']
    assert all(file_hash(ROOT/name) == digest for name, digest in metadata['hashes'].items())
    code = 'from pathlib import Path;import hashlib,json;expected='+repr(metadata['hashes'])+';assert all(hashlib.sha256((Path("/app")/n).read_bytes()).hexdigest()==v for n,v in expected.items());print("RUNNING_CONTAINER_SOURCE_HASHES_OK")'
    run(['docker', 'exec', 'xuebao-bot', 'python', '-B', '-c', code])
    code = 'import urllib.request,json;d=json.load(urllib.request.urlopen("http://127.0.0.1:8787/api/healthcheck",timeout=15));print(json.dumps({k:d[k] for k in ("status","ready","checks") if k in d},ensure_ascii=False));assert d.get("ready") is True'
    run(['docker', 'exec', 'xuebao-ops-panel', 'python', '-B', '-c', code], timeout=25)
    metadata['health_verified_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    META.write_text(json.dumps(metadata, indent=2))
    print('DEPLOYED_IMAGE_AND_SOURCE_HASHES_OK', image_id, flush=True)
