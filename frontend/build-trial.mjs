// Bundle just the lab, with a sanitized snapshot and all fonts inline.
import {build} from 'vite'
import react from '@vitejs/plugin-react'
import {existsSync,writeFileSync,mkdirSync} from 'node:fs'
import {execFileSync} from 'node:child_process'
import {fileURLToPath} from 'node:url'
import path from 'node:path'

const frontend=fileURLToPath(new URL('.',import.meta.url))
const root=path.dirname(frontend)
const dir=path.join(root,'output','trial')
mkdirSync(dir,{recursive:true})
const local=path.join(root,'.venv',process.platform==='win32'?'Scripts/python.exe':'bin/python')
const data=JSON.parse(execFileSync(process.env.PYTHON_BIN || (existsSync(local)?local:'python'),['-c',
  'import json;from api.lab import publication;print(json.dumps(publication(),allow_nan=False))'],{cwd:root,encoding:'utf8'}))
if(!data.full || !data.audit || !data.agent || !data.legacy || !data.forward)throw Error('Complete the studies before distributing a trial')
data.forward.live.models=[]
const result=await build({configFile:false,root:frontend,plugins:[react()],publicDir:false,define:{'process.env.NODE_ENV':'"production"'},
  build:{write:false,lib:{name:'YinceTrial',entry:path.join(frontend,'src/trial.jsx'),formats:['iife']}}})
const files=(Array.isArray(result)?result[0]:result).output
const code=files.find(f=>f.type==='chunk').code
const css=files.find(f=>f.fileName.endsWith('.css')).source
const html=`<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; font-src data:; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>YINCE · 策略验证实验室</title><style>${css}
.switch-language{display:block;margin:10px 5% 0 auto;background:none;border:none;cursor:pointer}.lab{padding-top:14px}
</style><body><div id="root"></div>
<script>window.trialData=${JSON.stringify(data).replaceAll('<','\\u003c')}</script><script>${code.replaceAll('</script','<\\/script')}</script></body></html>`
writeFileSync(path.join(dir,'YINCE.html'),html)

