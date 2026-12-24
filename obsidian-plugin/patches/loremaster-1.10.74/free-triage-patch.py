
import sys
p = sys.argv[1]
s = open(p).read()
assert 'lmAddFreeFooter' not in s
helpers = '''/* LOREMASTER FREE-TRIAGE PATCH v1 (1.10.74): compact "Answered by <provider> · Ask Remy" line under free-model replies. */
function lmAddFreeFooter(view,msgEl,provider,text){try{if(!msgEl)return;var row=msgEl.createDiv("ai-assistant-free-footer"),lab={groq:"Groq",nvidia:"NVIDIA",gemini:"Gemini"}[String(provider||"").toLowerCase()]||String(provider||"free model");row.createEl("span",{text:"Answered by "+lab,cls:"ai-assistant-free-label"});row.createEl("span",{text:" \\u00B7 ",cls:"ai-assistant-free-sep"});var b=row.createEl("button",{text:"Ask Remy",cls:"ai-assistant-ask-remy",attr:{"aria-label":"Send this question to Remy instead"}});b.addEventListener("click",function(){if(b.disabled)return;b.disabled=!0;b.setText("Sending\\u2026");view.lmAskRemy(text).then(function(){b.setText("Sent to Remy")}).catch(function(){b.disabled=!1;b.setText("Ask Remy")})})}catch(_){}}
/* END LOREMASTER FREE-TRIAGE PATCH helpers */
'''
anchor = '/* END REMY SIDEBAR-UPDATE PATCH helpers */\n'
assert s.count(anchor) == 1
s = s.replace(anchor, anchor + helpers)
old = 'this.enterHandoffMode(e,v.prompt_to_copy);return}await this.appendMessage("assistant",v.reply),'
assert s.count(old) == 1
new = ('this.enterHandoffMode(e,v.prompt_to_copy);return}'
       'if(v.status==="remy_escalated"){this.statusEl.setText("Sent to Remy\\u2026");this.statusEl.className="ai-assistant-status ai-assistant-status-online";await this.sendViaVault(e);return}'
       'let lmFreeEl=await this.appendMessage("assistant",v.reply);if(v.free_triage)lmAddFreeFooter(this,lmFreeEl,v.provider||v.actual_provider,e),')
s = s.replace(old, new)
old2 = 'async sendViaVault(e){'
assert s.count(old2) == 1
s = s.replace(old2, 'async lmAskRemy(e){await this.sendViaVault(e)}' + old2)
open(p, 'w').write(s)
print('patched js')

