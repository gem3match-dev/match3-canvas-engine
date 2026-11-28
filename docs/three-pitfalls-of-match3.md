# 三消游戏最容易踩的三个坑

> 写三消的人很多，但能一次写对的很少。这篇把我踩过的三个坑和正确做法写清楚。

## 一、可走步检测忘了换回

`_hasPossibleMove()` 要让玩家知道"还有没有得走"。常见写法是遍历所有相邻格子、试换一次、看是否产生三连。

问题在这：**试换之后必须换回去**。忘了换回，棋盘状态就被污染了，玩家会看到图形凭空变化，后面所有判断全错。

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

我第一次写就是漏了这句话，结果棋盘玩到一半会莫名多出三连，排查了两小时。

## 二、洗牌不兜底

棋盘无解时必须重排。很多人用 Fisher-Yates 洗完就完事——**但洗完仍可能无解**。

正确做法是洗完跑一次可走步检测，false 就递归再洗：

```js
function reshuffleSilent() {
  do {
    fisherYates(board);
  } while (!hasPossibleMove());
}
```

另外要**静默**洗牌，不弹提示。玩家看到棋盘变了但不该被打断。

## 三、属性色相未归一化

宝石类型判定如果直接用 RGB 距离比较，遇到高光或渐变叠加会误判成不同类型——看起来是同色，代码认为不是。

用色相归一化能稳定判定：

```js
const chroma = (c) => (Math.max(...c) - Math.min(...c)) || 1;
const norm = (c) => (c - Math.min(...c)) / chroma(c);
```

减最小值、除以色差，把亮度差异消掉，只保留色相信息。

## 关于这份实现

上面这些坑的完整解法，我整理成了一个纯 Canvas 2D 手写引擎：

- 零第三方依赖、零图片资源，整包 21.5 KB
- 1430 行代码，含中文注释
- 61 项自动化测试（引擎 51 项 + 全流程 10 项）全部通过
- 微信小游戏类目审核已通过

完整源码（MIT 开源，可先看代码）：[match3-canvas-engine](https://github.com/gem3match-dev/match3-canvas-engine)

如果需要含软著申请材料、上架流程文档的完整包，以及可直接二次开发上架的工程文件：
[爱发电 · 宝石三连完整源码](https://afdian.com/a/minigame-dev)

---

如果这篇帮你省下了排查时间，欢迎 star。
