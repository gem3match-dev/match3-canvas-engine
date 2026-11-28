# 宝石三连 · Match3 Engine


> **在线站点（可直接看效果）：https://gem3match-dev.github.io/match3-canvas-engine/**
>
> **买完整源码 · $19 USD** → https://www.paypal.com/invoice/p/#INV2-5E3P-B4F7-47WL-UERJ
>
> 引擎源码 MIT 开源，可先看代码、跑 61 项测试再决定是否购买完整包。

纯 **Canvas 2D** 手写三消引擎，**零第三方依赖、零图片资源**，整包仅 21.5 KB。
可直接作为微信小游戏、H5、桌面游戏的通用三消匹配层。

[![Tests](https://img.shields.io/badge/tests-61%20passing-brightgreen)]()
[![Size](https://img.shields.io/badge/size-21.5%20KB-blue)]()
[![Deps](https://img.shields.io/badge/dependencies-0-success)]()
[![License](https://img.shields.io/badge/license-MIT-lightgrey)]()

## 为什么值得看

多数三消实现依赖游戏引擎或第三方库，代码量与包体都大。这个实现只有两个源文件，
全部图形由 Canvas 2D 绘制，**逻辑与渲染彻底解耦**，可以直接抽取 `Match3Module`
复用到任意项目，不需要拖入任何构建工具。

## 核心模块

| 方法 | 作用 |
|---|---|
| `_findMatches()` | 行列双向扫描，找出所有三个及以上同色连续段 |
| `_hasPossibleMove()` | 遍历相邻交换判断是否还有可走步；**试换后必须换回**，否则棋盘状态被污染 |
| `_reshuffleSilent()` | 棋盘无解时静默重排：Fisher-Yates + 递归兜底，保证洗完一定有解 |
| `_safeType()` | 宝石类型判定，用**色相归一化**（减最小值再除以色差）抵抗高光叠加误判 |
| `comboCount` | 连击乘数用 `Math.min(comboCount, 5)` 封顶，避免分数指数爆炸 |

## 三个最容易踩的坑

### 1. 可走步检测忘了换回

`_hasPossibleMove()` 会真的执行交换来判断是否成三连。如果忘了交换回去，
棋盘状态被永久污染，玩家会看到图形凭空变化。第一版我就在这里翻过车。

```js
// 错误：试换后不还原
swap(a, b);
if (hasMatch()) return true;   // 棋盘已被污染

// 正确：无论结果如何都要换回
swap(a, b);
const matched = hasMatch();
swap(a, b);                     // 必须还原
if (matched) return true;
```

### 2. 洗牌不兜底

洗牌后棋盘仍可能无解。必须递归重洗直到有解，并且做成静默操作（不弹提示），
否则玩家会遇到"点了没反应"或有奇怪的提示。

### 3. 属性色相未归一化

直接用 RGB 距离比较宝石颜色，遇到高光或渐变叠加会误判成不同类型。
用色相归一化后判定稳定：

```js
const hue = (c) => (Math.max(...c) - Math.min(...c)) || 1;
const norm = (c) => (c - Math.min(...c)) / hue(c);
```

## 快速开始

```bash
# 引擎单元测试（51 项）
node test_engine.js

# 全流程无头测试（10 项，跑 825 帧）
node test_game_headless.js
```

预期输出：

```
engine tests:   51 passed, 0 failed
headless tests: 10 passed, 0 failed (825 frames)
```

## 文件说明

```
game/engine.js          Match3Module 核心引擎（约 520 行）
game.js                 完整小游戏主程序（菜单 / 对局 / 计分 / 分享）
test_engine.js          引擎单元测试 51 项
test_game_headless.js   全流程无头测试 10 项
```

## 适用场景

- 微信小游戏 / 抖音小游戏 的休闲三消玩法底座
- H5 网页小游戏，无构建工具直接引入
- 桌面端 Electron 小游戏
- 需要「消除」机制的其他品类（如合成、连线）的匹配层复用
- 教学示例：想读一份小而完整的游戏循环实现

## 关于作者

独立开发者，微信小游戏《宝石三连》作者。

- 完整实现与商业授权（$19 USD，支持信用卡，无需 PayPal 账户）：https://www.paypal.com/invoice/p/#INV2-5E3P-B4F7-47WL-UERJ

如果这份引擎帮你省下了重写匹配算法的时间，欢迎 star；需要完整实现与商业授权请走上方 $19 链接。

## License

MIT（引擎部分可自由商用）。定制开发与技术支持请通过 https://www.paypal.com/invoice/p/#INV2-5E3P-B4F7-47WL-UERJ 联系。
