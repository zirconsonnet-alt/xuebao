import asyncio,hashlib,importlib,importlib.metadata,io,json,pathlib,sys,tempfile,urllib.request,zipfile

async def probe(label):
 import edge_tts
 with tempfile.TemporaryDirectory(prefix='tts-probe-') as directory:
  target=pathlib.Path(directory)/'voice.mp3'
  try:
   await asyncio.wait_for(edge_tts.Communicate(text='你好，这是雪豹语音诊断。',voice='zh-CN-XiaoyiNeural').save(str(target)),timeout=25)
   size=target.stat().st_size if target.exists() else 0
   print('TTS_PROBE',label,'OK','bytes',size,flush=True)
   assert size>1000
  except Exception as exc:
   print('TTS_PROBE',label,'FAILED',type(exc).__name__,'status',getattr(exc,'status',None),flush=True)

asyncio.run(probe('installed-'+importlib.metadata.version('edge-tts')))
with urllib.request.urlopen('https://pypi.org/pypi/edge-tts/7.3.1/json',timeout=20) as response: info=json.load(response)
asset=next(item for item in info['urls'] if item['filename'].endswith('.whl'))
with urllib.request.urlopen(asset['url'],timeout=30) as response: wheel=response.read()
assert hashlib.sha256(wheel).hexdigest()==asset['digests']['sha256']
with tempfile.TemporaryDirectory(prefix='tts-new-version-') as directory:
 with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
  assert all(pathlib.Path(directory,path).resolve().is_relative_to(pathlib.Path(directory).resolve()) for path in archive.namelist())
  archive.extractall(directory)
 for name in list(sys.modules):
  if name=='edge_tts' or name.startswith('edge_tts.'):del sys.modules[name]
 sys.path.insert(0,directory);importlib.invalidate_caches()
 print('TEST_NEW_VERSION','7.3.1','wheel_sha256_verified',flush=True)
 asyncio.run(probe('isolated-7.3.1'))
