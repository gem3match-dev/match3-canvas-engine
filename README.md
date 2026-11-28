# 宝石三连 · Match3 Engine

纯 **Canvas 2D** 手写三消引擎，**零第三方依赖、零图片资源**，整包仅 21.5 KB。
可用作微信小游戏、H5、桌面游戏的通用三消匹配层。

## 为什么值得看

市面上多数三消实现依赖游戏引擎或第三方库，代码量与包体都大。这个实现只有两个文件，
全部图形由 Canvas 2D 绘制，逻辑与渲染彻底解耦，可以直接抽取 `Match3Module` 复用到任意项目。

## 核心模块

| 方法 | 作用 |
|---|---|
| `_findMatches()` | 行列双向扫描，找出所有三个及以上同色连续段 |
| `_hasPossibleMove()` | 遍历相邻交换，判断是否还有可走步；**试换后必须换回**，否则棋盘状态被污染 |
| `_reshuffleSilent()` | 棋盘无解时静默重排：Fisher-Yates 洗牌 + 递归兜底，保证洗完一定有解 |
| `_safeType()` | 宝石类型判定，用**色相归一化**（减最小值再除以色差）抵抗高光叠加误判 |

连击乘数用 `Math.min(comboCount, 5)` 封顶，避免分数指数爆炸。

## 三个最容易踩的坑

1. **可走步检测忘了换回**
   `_hasPossibleMove()` 会真的执行交换来判断是否成三连。如果忘了交换回去，
   棋盘状态被永久污染，玩家会看到图形凭空变化。第一版我就在这里翻过车。

2. **洗牌不兜底**
   洗牌后棋盘仍可能无解。必须递归重洗直到有解，并且做成静默操作（不弹提示），
   否则玩家会遇到"点了没反应"或奇怪的提示。

3. **属性色相未归一化**
   直接用 RGB 距离比较宝石颜色，遇到高光/渐变叠加会误判成不同类型。
   用色相归一化后判定稳定。

## 快速开始

```bash
# 引擎单元测试（51 项）
node test_engine.js

# 全流程无头测试（10 项，跑 825 帧）
node test_game_headless.js
```

## 文件说明

```
game/engine.js          Match3Module 核心引擎
game.js                 完整小游戏主程序（菜单 / 对局 / 计分 / 分享）
test_engine.js          引擎单元测试 51 项
test_game_headless.js   全流程无头测试 10 项
```

## 测试结果

```
engine tests:  51 passed, 0 failed
headless tests: 10 passed, 0 failed (825 frames)
```

## 相关

- 完整源码（含商业授权）：https://afdian.com/a/minigame-dev
- 项目说明与截图：https://rentry.org/gem3-match3
- 作者作品页：https://www.proginn.com/w/1599020

## License

MIT（引擎部分）。商用授权与技术支持见上方链接。
