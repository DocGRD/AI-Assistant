import sys
src, dst = sys.argv[1], sys.argv[2]
s = open(src, encoding="utf-8").read()
def rep(old, new, count=1):
    global s
    n = s.count(old)
    assert n == count, (n, old[:90])
    s = s.replace(old, new)

rep('this.countTimer=null;this.plugin=t}', 'this.countTimer=null;this.statusDotEl=null;this.pendingApprovals=0;this.pendingGoals=0;this.toolbarOnline=!1;this.plugin=t}')

rep('this.modeEl=s.createEl("span",{cls:"ai-assistant-mode"});',
    'this.modeEl=s.createEl("span",{cls:"ai-assistant-mode"}),this.statusDotEl=s.createEl("span",{cls:"ai-assistant-status-dot",attr:{"aria-label":"Connection status",title:"Connecting..."}});')

old_end = 'attr:{title:"Refresh status"}}).addEventListener("click",()=>this.loadStatus())}providerLabel(e){'
menu = ('attr:{title:"Refresh status"}}).addEventListener("click",()=>this.loadStatus());'
 'let lmMore=r.createEl("button",{text:"\\u22EF",cls:"ai-assistant-more-btn",attr:{"aria-label":"More options",title:"More options"}});'
 'lmMore.addEventListener("click",lmEv=>this.openMobileMoreMenu(lmEv,lmMore))}'
 'openMobileMoreMenu(e,t){let s=new I.Menu;'
 's.addItem(i=>i.setTitle("Actions").setIcon("zap").onClick(()=>this.openActionsMenu(e))),'
 's.addItem(i=>i.setTitle("+ Note (add a note as context)").setIcon("file-plus").onClick(()=>this.openNotePicker())),'
 's.addItem(i=>i.setTitle("+ Selection (attach selected text)").setIcon("text-select").onClick(()=>this.captureSelection())),'
 's.addItem(i=>i.setTitle("Attach a file (document or image)").setIcon("paperclip").onClick(()=>this.openAttachPicker())),'
 's.addSeparator(),'
 'this.relatedPaths.length&&s.addItem(i=>i.setTitle("Related notes ("+this.relatedPaths.length+") \\u2014 add to context").setIcon("link").onClick(()=>this.openRelatedMenu(e))),'
 'this.toolbarOnline&&(s.addItem(i=>i.setTitle(this.pendingApprovals?"Approvals ("+this.pendingApprovals+")":"Approvals").setIcon("inbox").onClick(()=>void this.plugin.openApprovals("approvals"))),'
 's.addItem(i=>i.setTitle(this.pendingGoals?"Goals ("+this.pendingGoals+")":"Goals").setIcon("target").onClick(()=>void this.plugin.openApprovals("goals")))),'
 's.addItem(i=>i.setTitle("Today\'s briefing").setIcon("newspaper").onClick(()=>{let o=new Date().toISOString().slice(0,10);this.app.workspace.openLinkText("AI/Briefings/"+o+".md","",!1)})),'
 's.addSeparator();'
 'if(this.serviceOnline){for(let i of this.availableProviders)s.addItem(o=>o.setTitle("Provider: "+this.providerLabel(i)).setChecked(i===this.selectedProvider).onClick(()=>{this.selectedProvider=i,this.buildProviderBar(),this.updateInputPlaceholder()}));s.addSeparator()}'
 's.addItem(i=>i.setTitle("Private (only providers that don\'t train on data)").setIcon(this.isPrivate?"lock":"unlock").setChecked(this.isPrivate).onClick(()=>{this.isPrivate=!this.isPrivate,this.isPrivate||(this.allowWebuiOnPrivate=!1),this.buildProviderBar(),this.updateInputPlaceholder()})),'
 's.addSeparator(),'
 's.addItem(i=>i.setTitle("Refresh status").setIcon("refresh-cw").onClick(()=>void this.loadStatus())),'
 's.addItem(i=>i.setTitle("Clear chat").setIcon("trash").onClick(()=>this.clearMessages())),'
 's.addItem(i=>i.setTitle("Settings").setIcon("settings").onClick(()=>this.openSettings()));'
 'let n=t.getBoundingClientRect();s.showAtPosition({x:n.right,y:n.top},document)}'
 'updateStatusDot(){var n,i,o,r,c;let e=(i=(n=this.statusEl)==null?void 0:n.classList.contains("ai-assistant-status-online"))!=null?i:!1,t=(r=(o=this.statusEl)==null?void 0:o.getText())!=null?r:"",s=(c=this.statusEl)==null?void 0:c.parentElement;'
 's&&(s.classList.toggle("lm-status-online",e),s.classList.toggle("lm-status-offline",!e)),'
 'this.statusDotEl&&(this.statusDotEl.className="ai-assistant-status-dot "+(e?"lm-dot-online":t.startsWith("Connecting")?"lm-dot-connecting":"lm-dot-offline"),this.statusDotEl.setAttribute("title",t||"Connecting..."),this.statusDotEl.setAttribute("aria-label",t||"Connecting..."))}'
 'updateMobileToolbar(){this.toolbarEl&&this.toolbarEl.classList.toggle("lm-has-pending",this.pendingApprovals>0||this.pendingGoals>0)}'
 'providerLabel(e){')
rep(old_end, menu)

rep('this.statusEl.className="ai-assistant-status ai-assistant-status-online",this.serviceOnline=!0,',
    'this.statusEl.className="ai-assistant-status ai-assistant-status-online",this.updateStatusDot(),this.serviceOnline=!0,')
rep('this.statusEl.className="ai-assistant-status ai-assistant-status-offline",this.serviceOnline=!1,',
    'this.statusEl.className="ai-assistant-status ai-assistant-status-offline",this.updateStatusDot(),this.serviceOnline=!1,')
rep('this.statusEl.setText("Sent to Remy\\u2026");this.statusEl.className="ai-assistant-status ai-assistant-status-online";',
    'this.statusEl.setText("Sent to Remy\\u2026");this.statusEl.className="ai-assistant-status ai-assistant-status-online";this.updateStatusDot();')
rep('this.statusEl.setText("\\u26A0 Last request failed \\u2014 see the message above."),this.statusEl.className="ai-assistant-status ai-assistant-status-offline"',
    'this.statusEl.setText("\\u26A0 Last request failed \\u2014 see the message above."),this.statusEl.className="ai-assistant-status ai-assistant-status-offline",this.updateStatusDot()')

import re
BT = chr(96)
m = re.findall(r'this\.statusEl\.setText\(' + BT + r'\\u2713 \$\{[a-z]+\.toUpperCase\(\)\} \\u2014 \$\{[a-z]+\.timestamp\}' + BT + r'\)', s)
print("reply status matches", m)
assert len(m) == 1
rep(m[0], m[0] + ',this.updateStatusDot()')

rep('this.relatedEl.createEl("button",{text:`Related notes (${e.length}) \\u25BE`,cls:"ai-assistant-related-dropdown",',
    'lmRelBtn=this.relatedEl.createEl("button",{text:`Related notes (${e.length}) \\u25BE`,cls:"ai-assistant-related-dropdown",')
rep('addEventListener("click",s=>this.openRelatedMenu(s))}',
    'addEventListener("click",s=>this.openRelatedMenu(s)),lmRelBtn.setAttribute("data-mobile-label","\\\uD83D\\\uDD17 Related ("+e.length+")")}')

rep('this.toolbarEl.style.display="flex",this.approvalsBtn.setText(',
    'this.toolbarEl.style.display="flex",this.pendingApprovals=r.length,this.pendingGoals=d,this.toolbarOnline=!0,this.updateMobileToolbar(),this.approvalsBtn.setText(')
rep('catch(a){this.toolbarEl.style.display="none"}}async renderApprovalsInto(',
    'catch(a){this.toolbarEl.style.display="none",this.pendingApprovals=0,this.pendingGoals=0,this.toolbarOnline=!1,this.updateMobileToolbar()}}async renderApprovalsInto(')

open(dst, "w", encoding="utf-8", errors="surrogatepass").write(s)
print("patched", dst)
