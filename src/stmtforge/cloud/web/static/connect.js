const url=location.origin+"/mcp";document.querySelectorAll("pre").forEach(p=>{p.textContent=p.textContent.replaceAll("https://YOUR-DOMAIN/mcp",url)});
document.getElementById("copy-url")?.addEventListener("click",async e=>{await navigator.clipboard.writeText(url);e.target.textContent="Copied"});
