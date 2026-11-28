// One request to a disposable, loopback-only T3 benchmark server.
const input = JSON.parse(await new Promise(resolve => {
  let s = ""; process.stdin.setEncoding("utf8").on("data", b => s += b).on("end", () => resolve(s));
}));
const {port, token, tag, payload} = input;
const url = 'http://127.0.0.1:' + port;
const r = await fetch(url+'/api/auth/websocket-ticket', {method:'POST',headers:{authorization:'Bearer '+token}});
if(!r.ok) throw Error('ticket HTTP '+r.status);
const {ticket} = await r.json();
const ws=new WebSocket(url.replace('http:','ws:')+'/ws?orchestrationProtocol=2&wsTicket='+encodeURIComponent(ticket));
const timeout=setTimeout(()=>{ws.close();process.exit(2)},120000);
ws.onopen=()=>ws.send(JSON.stringify({_tag:'Request',id:'1',tag,payload,headers:[]}));
ws.onmessage=({data})=>{
  const message=JSON.parse(data);
  if(message._tag!=='Exit' || message.requestId!=='1') return;
  clearTimeout(timeout); ws.close();
  console.log(JSON.stringify(message.exit));
};
ws.onerror=()=>{clearTimeout(timeout);process.exit(1)};
