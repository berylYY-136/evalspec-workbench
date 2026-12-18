// EvalSpec 的 ego(lite) 脚本示例。
// 工作台会自动建一个只属于本条用例的 Space，并在脚本里备好这些变量：
//   task      当前 Space（收尾时工作台会自动 task.finish）
//   page      Space 里的页面 p1
//   input     本条用例的 input 字段
//   caseData  整条用例（含 id、kind、title、expected 等）
// 用 return 返回一段文本，工作台拿它去做「必须出现 / 禁止出现 / 正则」断言判分。
//
// 在 ego-browser 里能用的写法：page.goto / page.snapshot / page.fill /
// page.click / page.waitForSelector / page.evaluate / page.title 等，
// 完整清单看安装后 `ego-browser skill` 打印的指南。

await page.goto("https://example.com");

const title = await page.title();
const snap = await page.snapshot({ scope: "full_page" });

return "页面标题：" + title + "\n" + String(snap).slice(0, 400);