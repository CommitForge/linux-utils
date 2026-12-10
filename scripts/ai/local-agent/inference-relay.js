const http=require('node:http');
const contexts=JSON.parse(process.env.MINT_AI_CONTEXT_LIMITS||'{}');
const get=new Set(['/','/api/tags','/api/version','/api/ps','/v1/models']);
const post=new Set(['/api/show','/api/chat','/api/generate','/api/embed','/api/embeddings','/v1/chat/completions','/v1/completions','/v1/embeddings']);
let active=0;
const server=http.createServer((req,res)=>{
 const method=req.method,path=req.url;
 function error(code,msg){if(!res.headersSent){res.writeHead(code,{'content-type':'application/json'});res.end(JSON.stringify({error:msg}));}else res.destroy();}
 if(!((method==='GET'&&get.has(path))||(method==='POST'&&post.has(path)))){req.resume();return error(403,'Only local model discovery and inference are allowed');}
 if(active>=8){req.resume();return error(429,'Too many concurrent requests');}
 active++; let upstream;
 res.once('close',()=>{active--; if(upstream&&!res.writableFinished)upstream.destroy();});
 let chunks=[],size=0,rejected=false;
 req.on('error',()=>{if(upstream)upstream.destroy();error(400,'Request error');});
 req.on('data',c=>{if(rejected)return;size+=c.length;if(size>16*1024*1024){rejected=true;chunks=[];error(413,'Request too large');}else chunks.push(c);});
 req.on('end',()=>{
  if(rejected||res.destroyed)return;
  let body=Buffer.concat(chunks);
  if(method==='POST'){
   try{let j=JSON.parse(body);if(!j||typeof j!=='object'||Array.isArray(j))throw Error();
    const inference=['/api/chat','/api/generate','/v1/chat/completions','/v1/completions'].includes(path);
    const limit=contexts[j.model];
    if(inference&&(!Number.isInteger(limit)||limit<1024||limit>1048576))return error(409,'Context not configured for model '+String(j.model)+'. Run restrict-agent.sh context --model MODEL.');
    if(path==='/api/chat'||path==='/api/generate'){
      j.options=(j.options&&typeof j.options==='object'&&!Array.isArray(j.options))?j.options:{};
      const n=j.options.num_ctx;
      if(n!==undefined&&(!Number.isInteger(n)||n<1024||n>limit))return error(400,'Requested context exceeds the configured model context or is invalid');
      j.options.num_ctx=n===undefined?limit:n;
      if(j.keep_alive!==0)j.keep_alive='5m';
    }
    body=Buffer.from(JSON.stringify(j));
   }catch{return error(400,'Expected JSON object');}
  }
  upstream=http.request({hostname:'ollama',port:11434,path,method,headers:method==='POST'?{'content-type':'application/json','content-length':body.length}:{}},r=>{
   res.writeHead(r.statusCode||502,{'content-type':r.headers['content-type']||'application/octet-stream'});r.pipe(res);r.on('error',()=>res.destroy());
  });
  upstream.setTimeout(600000,()=>upstream.destroy());upstream.on('error',()=>error(503,'Local Ollama unavailable; check AI mode and protection report'));upstream.end(body);
 });
});
server.requestTimeout=120000;server.headersTimeout=30000;server.listen(11434,'0.0.0.0');
