const {pathToFileURL} = require('node:url');
const path = require('node:path');
const ACTIONS = new Set(['info','prerequisites','models','webui','preflight','save','safe','live','stop','pull','import','provision','compare','keyword','control','builtin_control','duke_probe','duke_models','duke_chat','verify','export','intake']);
const PATH_FIELDS = {corpus:'directory',bundle:'bundle',destination:'directory',submission:'json',control:'json'};
function trusted(event, contents, file) {
  return event.sender === contents && event.senderFrame === contents.mainFrame && event.senderFrame.url === pathToFileURL(file).href;
}
function sameOrigin(url, origin) {
  try { return new URL(url).origin === origin; } catch { return false; }
}
function requestAllowed(url, origin) {
  if (url.startsWith('blob:')) return sameOrigin(url.slice(5),origin);
  if(url.startsWith('data:'))return true;
  return sameOrigin(url.replace(/^ws:/,'http:').replace(/^wss:/,'https:'), origin);
}
function validAction(action,args) {
  if(!ACTIONS.has(action) || !args || Object.getPrototypeOf(args)!==Object.prototype) return false;
  return Object.keys(args).length<=12 && Object.values(args).every(v=>typeof v==='string'&&v.length<=8192);
}
function inside(file,root) { const rel=path.relative(root,file);return rel===''||(!rel.startsWith('..'+path.sep)&&rel!=='..'&&!path.isAbsolute(rel)); }
module.exports={trusted,sameOrigin,requestAllowed,validAction,inside,PATH_FIELDS};
