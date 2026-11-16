import datetime,json,pathlib,shutil,sqlite3,subprocess,sys
stage=pathlib.Path(__file__).resolve().parent
root=pathlib.Path('/home/bylou/xuebao')
payload=json.load(sys.stdin)
info=json.loads(subprocess.check_output(['docker','inspect','xuebao-bot'],text=True))[0]
release='deepseek-only-'+datetime.datetime.now().strftime('%Y%m%d%H%M%S')
backup=root/'backups'/release
backup.mkdir(parents=True,mode=0o700)
files=json.loads((stage/'files.json').read_text())
for name in files+['config/ai_support_secrets.json','config/ai_model_chains.json','config/ai_support.json']:
 p=root/name
 if p.exists():
  dst=backup/name; dst.parent.mkdir(parents=True,exist_ok=True); shutil.copy2(p,dst)
for db in [root/'data/ai_assistant/assistant_state.db']:
 if db.exists():
  with sqlite3.connect(db) as source,sqlite3.connect(backup/db.name) as target: source.backup(target)
config_dir=stage/'candidate-config'; config_dir.mkdir(mode=0o700)
for name in ['ai_support_secrets.json','ai_model_chains.json','ai_support.json']:
 obj=json.loads((root/'config'/name).read_text())
 if name=='ai_support_secrets.json': obj.update(deepseek_api_key=payload['deepseek_api_key'],deepseek_base_url='https://api.deepseek.com/v1')
 if name=='ai_model_chains.json': obj['llm_models']=['deepseek-flash']
 if name=='ai_support.json': obj['official_llm_fallback_model']='deepseek-flash'
 p=config_dir/name; p.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+'\n'); p.chmod(0o600)
metadata={'release':release,'backup':str(backup),'old_image':info['Image'],'old_image_name':info['Config']['Image'],'image':'xuebao-bot:'+release,'stage':str(stage),'files':files}
(stage/'metadata.json').write_text(json.dumps(metadata,indent=2)+'\n')
(backup/'metadata.json').write_text(json.dumps(metadata,indent=2)+'\n')
(stage/'Dockerfile').write_text('FROM xuebao-bot\nCOPY src/ /app/src/\n')
print(json.dumps(metadata))
