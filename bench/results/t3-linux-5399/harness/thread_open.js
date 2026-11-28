// ChromeDriver executes this as an async script body inside the page.
const [title, marker, done] = arguments;
const deadline = performance.now() + 22000;
const visible = element => {
  const box = element.getBoundingClientRect();
  return box.width > 0 && box.height > 0 && box.bottom > 0 &&
    box.top < innerHeight && getComputedStyle(element).visibility === "visible";
};
const exact = text => [...document.querySelectorAll("body *")].find(element =>
  element.childElementCount === 0 && element.textContent.trim() === text && visible(element)
);
function start() {
  const label = exact(title);
  if (!label) {
    if (performance.now() < deadline) return requestAnimationFrame(start);
    return done({error: "Missing sidebar thread", page: document.body.innerText.slice(0, 1800)});
  }
  const row = label.closest("a,button,[role=button]") || label;
  const started = performance.now();
  row.click();
  function check() {
    if (exact(marker)) return done({ms: performance.now() - started, href: location.href});
    if (performance.now() < deadline) return requestAnimationFrame(check);
    done({error: "Missing visible transcript", href: location.href,
      page: document.body.innerText.slice(-2300)});
  }
  requestAnimationFrame(check);
}
start();
