import sys
src=open('main.orig.js').read()
s=src
def rep(old,new,count=1):
    global s
    assert s.count(old)==count,(old,s.count(old))
    s=s.replace(old,new)

helpers='''/* REMY SIDEBAR-UPDATE PATCH v1: parse "## Update" sections from a chat note (heading line dropped; fenced code skipped). */
function lmParseUpdates(c){var out=[],lines=String(c).split("\\n"),cur=null,fence=!1;for(var i=0;i<lines.length;i++){var ln=lines[i];if(/^\\s*(```|~~~)/.test(ln))fence=!fence;if(!fence&&/^## /.test(ln)){cur&&out.push(cur.join("\\n"));cur=/^## Update\\b/i.test(ln)?[]:null;continue}cur&&cur.push(ln)}cur&&out.push(cur.join("\\n"));return out.map(function(x){return x.trim()}).filter(function(x){return x})}
/* END REMY SIDEBAR-UPDATE PATCH helpers */
'''
rep('/* END REMY-WAKE PATCH helpers */\n','/* END REMY-WAKE PATCH helpers */\n'+helpers)

# 1. first reply stops before any ## Update section
rep(r'''([\s\S]+?)(?:---|$)/),p=d?d[1].trim():"Response received (see vault note).";t.remove(),await this.appendMessage("assistant",p),this.focusInput();return}''',
    r'''([\s\S]+?)(?:---|\n## Update\b|$)/),p=d?d[1].trim():"Response received (see vault note).";t.remove(),await this.appendMessage("assistant",p),await this.lmChatReplied(e),this.focusInput();return}''')
# error + handoff branches
rep('''t.remove(),await this.appendErrorMessage("Watcher returned an error. Check the vault note."),this.focusInput();return}''',
    '''t.remove(),await this.appendErrorMessage("Watcher returned an error. Check the vault note."),await this.lmChatReplied(e),this.focusInput();return}''')
rep('''then set assistant-status back to pending."),this.focusInput();return}''','''then set assistant-status back to pending."),await this.lmChatReplied(e),this.focusInput();return}''')
# 2. start watching when poll starts
rep('pollVaultResponse(e,t){let a=Date.now(),o=async()=>{','pollVaultResponse(e,t){this.lmWatchChat(e);let a=Date.now(),o=async()=>{')
# 3. methods
methods=r'''lmWatchChat(path){if(!this.lmChats){this.lmChats=new Map;this.registerEvent(this.app.vault.on("modify",f=>{let st=this.lmChats&&this.lmChats.get(f.path);if(!st)return;window.clearTimeout(st.timer);st.timer=window.setTimeout(()=>void this.lmRenderUpdates(f.path,!0),1500)}))}if(!this.lmChats.has(path)){this.lmChats.set(path,{replied:!1,shown:[],timer:null,busy:!1,again:!1});if(this.lmChats.size>10){let k=this.lmChats.keys().next().value;this.lmChats.delete(k)}}}async lmChatReplied(path){let st=this.lmChats&&this.lmChats.get(path);if(!st)return;st.replied=!0;await this.lmRenderUpdates(path,!1)}lmBuildUpdate(text){let n=this.messagesEl.createDiv("ai-assistant-message ai-assistant-assistant ai-assistant-update"),a=n.createDiv("ai-assistant-label-row");a.createEl("span",{text:"Assistant \u00B7 Update",cls:"ai-assistant-label"});a.createEl("button",{text:"\u{1F50A}",cls:"ai-assistant-speak-btn",attr:{"aria-label":"Read aloud"}}).addEventListener("click",()=>this.plugin.reader.readText(text,n));let o=n.createDiv("ai-assistant-body");return I.MarkdownRenderer.render(this.app,text,o,"",this).catch(()=>o.setText(text)),n}async lmRenderUpdates(path,notify){let st=this.lmChats&&this.lmChats.get(path);if(!st||!st.replied)return;if(st.busy){st.again=!0;return}st.busy=!0;try{do{st.again=!1;let f=this.app.vault.getFileByPath(path);if(!f)break;let c=await this.app.vault.read(f),ups=lmParseUpdates(c),added=0;for(let i=0;i<ups.length;i++){let sh=st.shown[i];if(!sh){st.shown[i]={text:ups[i],el:this.lmBuildUpdate(ups[i])};added++}else if(sh.text!==ups[i]){let el=this.lmBuildUpdate(ups[i]);sh.el.replaceWith(el);st.shown[i]={text:ups[i],el:el}}}added&&(this.scrollToBottom(),notify&&new I.Notice("Remy added an update to your chat"))}while(st.again)}catch(_){}finally{st.busy=!1}}'''
rep('enterHandoffMode(e,t){',methods+'enterHandoffMode(e,t){')
open('main.patched.js','w').write(s)
