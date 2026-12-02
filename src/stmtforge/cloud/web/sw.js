// App-shell cache only. API responses (financial data) are never cached.
const V="sf-v3",SHELL=["/app","/static/app.css","/static/app.js","/static/icon.svg","/static/bricolage.woff2","/static/icon-192.png","/manifest.webmanifest"];
self.addEventListener("install",e=>{e.waitUntil(caches.open(V).then(c=>c.addAll(SHELL)));self.skipWaiting()});
self.addEventListener("activate",e=>{e.waitUntil(caches.keys().then(ks=>Promise.all(ks.filter(k=>k!==V).map(k=>caches.delete(k)))));self.clients.claim()});
self.addEventListener("fetch",e=>{const u=new URL(e.request.url);if(e.request.method!=="GET"||u.origin!==location.origin)return;
if(u.pathname.startsWith("/api/")||u.pathname.startsWith("/auth/")||u.pathname.startsWith("/mcp")||u.pathname.startsWith("/oauth"))return;
e.respondWith(fetch(e.request).then(r=>{if(r.ok&&SHELL.includes(u.pathname)){const c=r.clone();caches.open(V).then(x=>x.put(e.request,c))}return r}).catch(()=>caches.match(e.request).then(r=>r||caches.match("/app"))))});
