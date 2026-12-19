// Menu commands reuse the panel's validation, file pickers and consent dialogs.
function template(command,openFolder,help,platform=process.platform){
  const item=(label,id,accelerator)=>({label,accelerator,click:()=>command(id)});
  const menus=[
    {label:'File',submenu:[
      item('Choose frozen corpus…','corpus','CmdOrCtrl+O'),
      item('Open comparison folder / ZIP…','bundle'),
      item('Choose Blue control…','control'),
      item('Choose Harness submission…','submission'),
      {type:'separator'},item('Prepare handoff export…','export','CmdOrCtrl+Shift+E'),
      {label:'Open evidence folder',click:openFolder},
      {type:'separator'},{role:platform==='darwin'?'close':'quit',label:platform==='darwin'?'Close window':'Exit ARCADE'}]},
    {label:'Edit',submenu:[{role:'undo'},{role:'redo'},{type:'separator'},{role:'cut'},{role:'copy'},{role:'paste'},{role:'selectAll'}]},
    {label:'View',submenu:[
      item('Chat & files','chat','CmdOrCtrl+1'),item('Station setup','station','CmdOrCtrl+2'),
      item('Experiments & Blue tools','experiment','CmdOrCtrl+3'),item('Results & handoff','results','CmdOrCtrl+4'),
      item('Personal Duke chat','duke','CmdOrCtrl+5'),{type:'separator'},
      {role:'togglefullscreen'}]},
    {label:'Station',submenu:[item('Connect OpenWebUI','connect'),item('Disconnect chat','disconnect'),
      item('Clear member session…','clear'),{type:'separator'},item('Check installed services','prerequisites'),
      item('Check SAFE environment','preflight'),item('Manage station / LIVE mode…','station')]},
    {role:'windowMenu'},
    {label:'Help',submenu:[{label:'Team guides',click:()=>help('guides')},
      {label:'Deployment & single-window guide',click:()=>help('desktop')},
      {label:'About ARCADE',click:()=>help('about')}]}
  ];
  if(platform==='darwin')menus.unshift({role:'appMenu'});
  return menus;
}
module.exports={template};
