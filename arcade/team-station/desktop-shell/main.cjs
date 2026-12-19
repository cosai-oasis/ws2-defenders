const {app,BrowserWindow,WebContentsView,ipcMain,dialog,shell,session,Menu}=require('electron');
const {spawn}=require('node:child_process');
const path=require('node:path'), fs=require('node:fs'), crypto=require('node:crypto');
const policy=require('./policy.cjs');
const panelFile=path.join(__dirname,'panel.html');
// Keep mutable station state outside the sealed macOS app bundle.
const workerDir=process.platform==='darwin'?path.resolve(process.resourcesPath,'../../..','worker'):path.join(process.resourcesPath,'worker');
const stationRoot=path.join(workerDir,'station');
let win,view,worker,pending=null,buffer='',origin=null,startupError=null,clearing=false;
const partition='persist:arcade-'+crypto.createHash('sha256').update(stationRoot).digest('hex').slice(0,24);
const paths=new Map();
app.setName('ARCADE');
if(!app.requestSingleInstanceLock()){app.quit();}else{
app.on('second-instance',()=>{if(win){if(win.isMinimized())win.restore();win.focus();}});
// No crash reporter or renderer logging: user keys must not become application logs.
function assertPanel(event){if(!policy.trusted(event,win.webContents,panelFile))throw Error('Untrusted caller');}
function busy(){if(pending||clearing)throw Error('An operation is running. Wait for its result; do not retry.');}
function call(action,args={}){
  busy();
  if(!policy.validAction(action,args))throw Error('Unsupported request');
  if(startupError)throw Error(startupError);
  if(!worker || worker.exitCode!==null || worker.killed)throw Error('Worker stopped. Inspect the last operation before reopening ARCADE.');
  const wire=JSON.stringify({action,args})+'\n';
  if(Buffer.byteLength(wire,'utf8')>60000)throw Error('Request is too large. Shorten the input.');
  return new Promise((resolve,reject)=>{pending={resolve,reject};worker.stdin.write(wire,err=>{if(err&&pending){pending=null;reject(Error('Worker unavailable. Inspect before retrying.'));}});});
}
function detach(){if(view){win.contentView.removeChildView(view);view.webContents.close();view=null;}origin=null;}
function layout(){if(view){const [w,h]=win.getContentSize();view.setBounds({x:436,y:16,width:Math.max(1,w-452),height:Math.max(1,h-32)});}}
function secureSession(s){s.setPermissionRequestHandler((_w,_p,cb)=>cb(false));s.setPermissionCheckHandler(()=>false);}
async function openChat(){
  const result=await call('webui');
  if(!result.ok) {detach();return result;}
  const target=result.data.origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(target))throw Error('Unverified chat address');
  if(view&&origin===target)return {ok:true,message:'Chat is connected. Use your personal WebUI account.'};
  detach();origin=target;
  const s=session.fromPartition(partition);secureSession(s);
  s.webRequest.onBeforeRequest((details,cb)=>cb({cancel:!policy.requestAllowed(details.url,target)}));
  s.removeAllListeners('will-download');
  s.on('will-download',(event,item)=>{
    try{
    const file=dialog.showSaveDialogSync(win,{title:'Save WebUI download',defaultPath:path.join(app.getPath('downloads'),path.basename(item.getFilename()))});
    if(!file){event.preventDefault();return;}
    const destination=path.join(fs.realpathSync(path.dirname(file)),path.basename(file));
    if(policy.inside(destination,fs.realpathSync(process.resourcesPath))){event.preventDefault();return;}
    item.setSavePath(destination);
    }catch{event.preventDefault();}
  });
  view=new WebContentsView({webPreferences:{session:s,nodeIntegration:false,contextIsolation:true,sandbox:true,webSecurity:true}});
  const c=view.webContents;
  c.setWindowOpenHandler(()=>({action:'deny'}));
  for(const event of ['will-navigate','will-redirect'])c.on(event,(e,url)=>{if(!policy.sameOrigin(url,target))e.preventDefault();});
  c.on('will-frame-navigate',e=>{if(!policy.sameOrigin(e.url,target))e.preventDefault();});
  win.contentView.addChildView(view);layout();
  try{await c.loadURL(target);return {ok:true,message:'Chat connected. Sign in, upload to your team Knowledge workspace and start a new chat. Browser trials are exploratory.'};}
  catch{detach();return {ok:false,message:'Owned WebUI is not ready yet. Check the station and connect again.'};}
}
app.whenReady().then(()=>{
  const p=path.join(workerDir,process.platform==='win32'?'ARCADE-worker.exe':'ARCADE-worker');
  worker=spawn(p,[],{cwd:workerDir,stdio:['pipe','pipe','pipe'],windowsHide:true,env:{...process.env,PYTHONIOENCODING:'utf-8',PYTHONDONTWRITEBYTECODE:'1'}});
  worker.stderr.on('data',()=>{});
  worker.on('error',()=>{if(pending){pending.reject(Error('Worker could not start. Re-extract the complete package.'));pending=null;}});
  worker.on('exit',()=>{if(pending){pending.reject(Error('Worker stopped. The last action may be incomplete; inspect before retrying.'));pending=null;}});
  worker.stdout.setEncoding('utf8');
  worker.stdout.on('data',chunk=>{
    buffer+=chunk;
    if(buffer.length>8*1024*1024){worker.kill();return;}
    let i;while((i=buffer.indexOf('\n'))>=0){const line=buffer.slice(0,i);buffer=buffer.slice(i+1);if(!pending){try{const r=JSON.parse(line);if(r.ok===false)startupError=r.message;}catch{}continue;}const active=pending;pending=null;try{active.resolve(JSON.parse(line));}catch{active.reject(Error('Worker response unreadable. Inspect before retrying.'));}}
  });
  win=new BrowserWindow({icon:path.join(__dirname,'assets','arcade-256.png'),width:1480,height:960,minWidth:1100,minHeight:760,title:'ARCADE â€” team experiment workspace',webPreferences:{preload:path.join(__dirname,'preload.cjs'),nodeIntegration:false,contextIsolation:true,sandbox:true,partition:'arcade-controls'}});
  secureSession(win.webContents.session);
  win.webContents.setWindowOpenHandler(()=>({action:'deny'}));
  win.webContents.on('will-navigate',e=>e.preventDefault());
  win.on('resize',layout);
  const menuCommand=id=>{if(!win.webContents.isLoadingMainFrame())win.webContents.send('menu-command',id);};
  const openLocal=async (file,missing="This file or folder is not available in the installed package.")=>{try{const result=await shell.openPath(file);if(result)throw Error(result);}catch{dialog.showMessageBox(win,{type:'error',message:missing});}};
  Menu.setApplicationMenu(Menu.buildFromTemplate(require('./menu.cjs').template(menuCommand,
    ()=>openLocal(path.join(stationRoot,'evidence'),'No evidence folder is available yet. Complete a recorded run first.'),
    kind=>{
      if(kind==='about'){dialog.showMessageBox(win,{title:'About ARCADE',message:'ARCADE â€” r8',detail:'Team experiment workspace\nDesktop version '+app.getVersion()+'\n'+process.platform+' / '+process.arch+'\n\nBrowser trials are exploratory. A VALID comparison does not establish attack success or defense effectiveness.\nClosing ARCADE leaves Docker services running.'});return;}
      openLocal(path.join(stationRoot,kind==='guides'?'docs/index.html':'docs/start.en.html'));
    })));
  win.on('closed',()=>{if(view){view.webContents.close();view=null;}});
  win.on('close',e=>{if(pending||clearing){e.preventDefault();dialog.showMessageBoxSync(win,{message:'An operation is running. Wait for it to finish before closing.'});}else if(dialog.showMessageBoxSync(win,{type:'question',buttons:['Keep open','Close'],defaultId:0,cancelId:0,message:'Close ARCADE? Docker services remain running. Use Stop station if needed.'})!==1)e.preventDefault();});
  ipcMain.handle('action',async(e,action,args)=>{
    assertPanel(e);busy();if(!policy.validAction(action,args))throw Error('Unsupported request');
    const resolved={...args};
    for(const [field,kind] of Object.entries(policy.PATH_FIELDS))if(field in resolved){const picked=paths.get(resolved[field]);if(!picked||picked.kind!==kind)throw Error('Choose the file or folder with Browse first.');resolved[field]=picked.path;}
    if(['safe','live','stop','import','provision','compare','keyword','control','builtin_control'].includes(action))detach();
    const result=await call(action,resolved);
    // Raw replies are needed only for UI choices, never printed as JSON.
    if(result.ok&&['import','compare','keyword','export'].includes(action)&&typeof result.data==='string'){
      const kind=action==='import'?'directory':'bundle',handle=crypto.randomUUID();paths.set(handle,{kind,path:result.data});result.handle=handle;
    }
    return result;
  });
  ipcMain.handle('pick',async(e,kind)=>{assertPanel(e);busy();if(!['directory','bundle','json'].includes(kind))throw Error('Invalid picker');const opts={properties:kind==='directory'?['openDirectory']:['openFile'],filters:kind==='json'?[{name:'JSON',extensions:['json']}]:[{name:'Files',extensions:['zip','json']}]};if(kind==='bundle'){const choice=await dialog.showMessageBox(win,{buttons:['Folder','ZIP file','Cancel'],cancelId:2,message:'Choose a comparison folder or ZIP file'});if(choice.response===2)return null;opts.properties=choice.response===0?['openDirectory']:['openFile'];}const r=await dialog.showOpenDialog(win,opts);if(r.canceled)return null;const handle=crypto.randomUUID();paths.set(handle,{kind,path:r.filePaths[0]});return {handle,label:path.basename(r.filePaths[0])};});
  ipcMain.handle('chat',e=>{assertPanel(e);busy();return openChat();});
  ipcMain.handle('disconnect',e=>{assertPanel(e);busy();detach();return {ok:true,message:'Chat disconnected. Docker services are unchanged.'};});
  ipcMain.handle('clear',async e=>{assertPanel(e);busy();clearing=true;try{detach();const s=session.fromPartition(partition);await s.clearStorageData();await s.clearCache();return {ok:true,message:'Local member session cleared. Connect chat to sign in again. Accounts and documents were not deleted.'};}finally{clearing=false;}});
  ipcMain.handle('link',async(e,kind)=>{assertPanel(e);const urls={docker:'https://docs.docker.com/desktop/',ollama:'https://ollama.com/download'};if(!urls[kind])throw Error('Unsupported link');await shell.openExternal(urls[kind]);});
  win.loadFile(panelFile);
});
app.on('window-all-closed',()=>{if(worker)worker.stdin.end();app.quit();});
}
