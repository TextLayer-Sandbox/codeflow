// Opens the page at argv[2], clicks the centre of the graph and prints the details panel as JSON.
const puppeteer = require(process.argv[3]);

(async () => {
  const browser = await puppeteer.launch({ headless: true, args: ["--no-sandbox", "--allow-file-access-from-files"] });
  const page = await browser.newPage();
  await page.setViewport({ width: 800, height: 600 });
  await page.goto("file://" + process.argv[2]);
  await new Promise((resolve) => setTimeout(resolve, 800));
  const box = await (await page.$("#cy")).boundingBox();
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  await new Promise((resolve) => setTimeout(resolve, 300));
  const result = await page.evaluate(() => {
    const details = document.getElementById("details");
    const note = details.querySelector(".note");
    return {
      visible: getComputedStyle(details).display !== "none",
      noteText: note ? note.textContent : null,
      boldCount: details.querySelectorAll("b").length,
    };
  });
  console.log(JSON.stringify(result));
  await browser.close();
})();
