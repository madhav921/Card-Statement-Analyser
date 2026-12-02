"use strict";
// Landing page: sticky header border, and the hero card tilts toward the pointer.
const head = document.getElementById("head");
const onScroll = () => head && head.classList.toggle("scrolled", scrollY > 8);
addEventListener("scroll", onScroll, { passive: true }); onScroll();
const card = document.getElementById("metal");
if (card && matchMedia("(hover:hover) and (prefers-reduced-motion:no-preference)").matches) {
  const stage = card.parentElement;
  stage.addEventListener("pointermove", (e) => {
    const r = card.getBoundingClientRect();
    const x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
    card.style.setProperty("--ry", ((x - 0.5) * 16).toFixed(2) + "deg");
    card.style.setProperty("--rx", ((0.5 - y) * 12).toFixed(2) + "deg");
    card.style.setProperty("--mx", (x * 100).toFixed(1) + "%");
    card.style.setProperty("--my", (y * 100).toFixed(1) + "%");
  });
  stage.addEventListener("pointerleave", () => { card.style.setProperty("--rx", "0deg"); card.style.setProperty("--ry", "0deg"); });
}
document.querySelectorAll("[data-mcp]").forEach((n) => { n.textContent = n.textContent.split("https://YOUR-DOMAIN/mcp").join(location.origin + "/mcp"); });
document.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", async () => {
  await navigator.clipboard.writeText(location.origin + "/mcp"); b.textContent = "Copied";
}));
