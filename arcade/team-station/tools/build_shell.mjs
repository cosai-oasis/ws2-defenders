// Run from an isolated build folder containing the pinned desktop-shell dependencies.
import {createRequire} from 'node:module';
import {pathToFileURL,fileURLToPath} from 'node:url';
import fs from 'node:fs';
import path from 'node:path';
const [source,worker,output]=process.argv.slice(2).map(v=>path.resolve(v));
const canonical=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../assets');
for(const name of ['arcade.ico','arcade.icns']){
  const asset=path.join(source,'assets',name);
  if(fs.lstatSync(asset).isSymbolicLink()||!fs.readFileSync(asset).equals(fs.readFileSync(path.join(canonical,name))))throw Error('Shell artwork mismatch: '+name);
}
if(!source||!worker||!output)throw Error('Usage: build_shell.mjs source-directory worker-directory output-directory');
if(fs.existsSync(output))throw Error('Output must be a new directory');
const require=createRequire(path.join(process.cwd(),'package.json'));
const {packager}=await import(pathToFileURL(require.resolve('@electron/packager')));
const {flipFuses,FuseVersion,FuseV1Options:F}=await import(pathToFileURL(require.resolve('@electron/fuses')));
const stage=path.join(process.cwd(),path.basename(output)+'-app');
fs.cpSync(source,stage,{recursive:true,errorOnExist:true,force:false});
for(const name of ['arcade.ico','arcade.icns']){
  if(!fs.readFileSync(path.join(stage,'assets',name)).equals(fs.readFileSync(path.join(canonical,name))))throw Error('Staged shell artwork mismatch: '+name);
}
const resource=path.join(process.cwd(),path.basename(output)+'-resources','worker');
fs.cpSync(worker,resource,{recursive:true,errorOnExist:true,force:false});
const results=await packager({dir:stage,out:output,platform:process.platform,arch:process.arch,
  name:'ARCADE',executableName:'ARCADE',appBundleId:'org.arcade.station',
  electronVersion:'45.2.2',asar:true,prune:true,overwrite:false,
  icon:path.join(stage,'assets',process.platform==='darwin'?'arcade.icns':'arcade.ico'),
  extraResource:process.platform==='darwin'?[]:[resource],win32metadata:{ProductName:'ARCADE',FileDescription:'ARCADE team experiment station'}});
for(const dir of results){
  if(process.platform==='darwin')fs.cpSync(resource,path.join(dir,'worker'),{recursive:true,errorOnExist:true,force:false});
  const exe=path.join(dir,process.platform==='darwin'?'ARCADE.app':process.platform==='win32'?'ARCADE.exe':'ARCADE');
  await flipFuses(exe,{version:FuseVersion.V1,resetAdHocDarwinSignature:process.platform==='darwin',[F.RunAsNode]:false,[F.EnableCookieEncryption]:true,
    [F.EnableNodeOptionsEnvironmentVariable]:false,[F.EnableNodeCliInspectArguments]:false,
    [F.EnableEmbeddedAsarIntegrityValidation]:true,[F.OnlyLoadAppFromAsar]:true});
  console.log(dir);
}
