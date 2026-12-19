const test=require('node:test'),assert=require('node:assert/strict');
const {template}=require('./menu.cjs');
test('menus expose workflows without executing LIVE, deletion or raw renderer code',()=>{
 const commands=[],help=[];let folders=0;
 const menus=template(id=>commands.push(id),()=>folders++,id=>help.push(id),'win32');
 for(const menu of menus)for(const item of menu.submenu||[])if(item.click)item.click();
 assert.deepEqual(commands,['corpus','bundle','control','submission','export','chat','station','experiment','results','duke','connect','disconnect','clear','prerequisites','preflight','station']);
 assert.deepEqual(help,['guides','desktop','about']);assert.equal(folders,1);
 const roles=menus.flatMap(m=>m.submenu||[]).map(x=>x.role);
 assert(!roles.includes('reload'));assert(!roles.includes('toggleDevTools'));
 assert.equal(menus[0].submenu.at(-1).role,'quit');
 const mac=template(()=>{},()=>{},()=>{},'darwin');assert.equal(mac[0].role,'appMenu');assert.equal(mac[1].submenu.at(-1).role,'close');
});
