global.window=global;
const fs=require('fs');const s=fs.readFileSync('main.patched.js','utf8');
// extract helper
const h=s.slice(s.indexOf('function lmParseUpdates'),s.indexOf('/* END REMY SIDEBAR-UPDATE PATCH helpers */'));
const mStart=s.indexOf('lmWatchChat(path){'),mEnd=s.indexOf('enterHandoffMode(e,t){');
const methods=s.slice(mStart,mEnd);
const pStart=s.indexOf('pollVaultResponse(e,t){'),pEnd=s.indexOf('enterHandoffMode(e,t){');
const poll=s.slice(pStart,pEnd);
let notices=[],handlers={};
const I={Notice:class{constructor(m){notices.push(m)}},MarkdownRenderer:{render:async(app,t,el)=>{el.text=t}}};
function mkEl(cls){const e={cls,children:[],text:'',parent:null,
 createDiv(c){const x=mkEl(c);x.parent=e;e.children.push(x);return x},
 createEl(t,o){const x=mkEl(o&&o.cls);x.text=o&&o.text;x.parent=e;e.children.push(x);x.addEventListener=()=>{};return x},
 remove(){if(e.parent)e.parent.children=e.parent.children.filter(c=>c!==e)},
 replaceWith(n){n.remove();const i=e.parent.children.indexOf(e);n.parent=e.parent;e.parent.children[i]=n}};return e}
let file={path:'AI/Chat/c.md'},content='';
const body=`return class T{ constructor(){this.messagesEl=mkEl('m');this.app={vault:{on:(ev,fn)=>{handlers[ev]=fn;return 1},getFileByPath:p=>file,read:async()=>content}};this.plugin={reader:{}};this.focused=0;}
registerEvent(){} scrollToBottom(){} focusInput(){this.focused++}
async appendMessage(r,t){const e=this.messagesEl.createDiv('msg');e.text=t;return e}
async appendErrorMessage(t){const e=this.messagesEl.createDiv('err');e.text=t}
${poll}}`;
eval(h);
const T=new Function('mkEl','I','handlers','lmParseUpdates','file','content',body)(mkEl,I,handlers,lmParseUpdates,file,content);
// content is a closure copy; use global getter instead
const assert=require('assert');
// parse tests
assert.deepStrictEqual(lmParseUpdates('x\n## Assistant Response\nhi\n\n## Update\n\n**Finished:** 1\n\nbody\n## Update\nsecond\n'),['**Finished:** 1\n\nbody','second']);
assert.deepStrictEqual(lmParseUpdates('## Update\n```\n## not heading\n```\nz\n## Other\nq'),['```\n## not heading\n```\nz']);
assert.deepStrictEqual(lmParseUpdates('## Assistant Response\nonly'),[]);
const real=fs.readFileSync('/home/box/obsidian/GRDobsRemote/AI/Chat/chat-2026-12-07T13-55-21.md','utf8');
const u=lmParseUpdates(real);assert.equal(u.length,1);assert(u[0].startsWith('**Finished:**'));
const reg=/## Assistant Response\s*\n+(?:\*\*Generated:\*\*[^\n]*\n+)?([\s\S]+?)(?:---|\n## Update\b|$)/;
const first=real.match(reg)[1].trim();assert(first.startsWith('Got it.')&&!first.includes('Update')&&first.endsWith('at the end of this reply.'));
console.log('parse ok');
// view flow: need content variable shared -> patch via getter
(async()=>{
 const view=new T();
 let cur='';view.app.vault.read=async()=>cur;
 const wait=view.messagesEl.createDiv('wait');
 cur='---\nassistant-status: pending\n---\nreq';
 // start poll but skip timers: call lmWatchChat directly like poll does
 view.lmWatchChat(file.path);
 assert.equal(typeof handlers.modify,'function');
 // modify before reply: nothing rendered
 cur=real;handlers.modify(file);await new Promise(r=>setTimeout(r,1700));
 assert.equal(view.messagesEl.children.filter(c=>c.cls&&c.cls.includes('update')).length,0);
 // reply delivered; update already present -> rendered without notice
 await view.appendMessage('assistant',first);await view.lmChatReplied(file.path);
 let ups=()=>view.messagesEl.children.filter(c=>c.cls&&c.cls.includes('update'));
 assert.equal(ups().length,1);assert.equal(notices.length,0);
 // a second Update arrives later
 cur=real+'\n## Update\n\nSecond **update**\n';handlers.modify(file);handlers.modify(file);await new Promise(r=>setTimeout(r,1700));
 assert.equal(ups().length,2);assert.equal(notices.length,1);
 // no duplicate on unrelated modify
 handlers.modify(file);await new Promise(r=>setTimeout(r,1700));assert.equal(ups().length,2);assert.equal(notices.length,1);
 // edited update re-renders in place
 cur=real+'\n## Update\n\nSecond **update** edited\n';handlers.modify(file);await new Promise(r=>setTimeout(r,1700));
 assert.equal(ups().length,2);assert(ups()[1].children.some(c=>c.text&&c.text.includes('edited')));
 // other file ignored
 handlers.modify({path:'other.md'});
 // poll integration: full pollVaultResponse path with timers
 const v2=new T();v2.app.vault.read=async()=>cur;let before=v2.messagesEl.children.length;
 const w2=v2.messagesEl.createDiv('w');
 const realST=global.setTimeout;global.setTimeout=(f,ms)=>realST(f,0);
 v2.pollVaultResponse(file.path,w2);
 await new Promise(r=>realST(r,300));global.setTimeout=realST;
 const kinds=v2.messagesEl.children.map(c=>c.cls);
 console.log(kinds.join(','));
 assert.deepStrictEqual(kinds,['msg','ai-assistant-message ai-assistant-assistant ai-assistant-update','ai-assistant-message ai-assistant-assistant ai-assistant-update']);
 assert.equal(v2.messagesEl.children[0].text,first);
 console.log('flow ok, notices:',notices);process.exit(0)
})().catch(e=>{console.error(e);process.exit(1)});
