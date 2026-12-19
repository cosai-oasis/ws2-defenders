const {test}=require('node:test'),a=require('node:assert/strict');
const p=require('./policy.cjs'),{pathToFileURL}=require('node:url');
test('only the trusted main frame can call desktop actions',()=>{
 const file=require('node:path').resolve('panel.html'),frame={url:pathToFileURL(file).href},contents={mainFrame:frame};
 a.equal(p.trusted({sender:contents,senderFrame:frame},contents,file),true);
 a.equal(p.trusted({sender:{},senderFrame:frame},contents,file),false);
 a.equal(p.trusted({sender:contents,senderFrame:{url:frame.url}},contents,file),false);
});
test('remote navigation and local file access stay blocked',()=>{
 const origin='http://127.0.0.1:3000';
 for(const u of ['file:///C:/secret','https://evil.test','http://127.0.0.1:4000','blob:https://evil.test/id'])a.equal(p.requestAllowed(u,origin),false);
 for(const u of [origin+'/api', 'ws://127.0.0.1:3000/ws','blob:'+origin+'/id'])a.equal(p.requestAllowed(u,origin),true);
});
test('only bounded string arguments reach fixed actions',()=>{
 a.equal(p.validAction('info',{}),true);
 for(const [action,args] of [['exec',{}],['info',null],['info',{x:[]}],['info',{x:'x'.repeat(8193)}]])a.equal(p.validAction(action,args),false);
});
