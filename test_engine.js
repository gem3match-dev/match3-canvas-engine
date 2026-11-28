/**
 * 引擎 v2 全面测试
 * 验证：关卡系统、连击倍率、提示、统计、死局重排
 */
const Match3 = require('./game/engine.js');
const { GRID, TYPES, ST, LEVELS, Match3: Engine } = Match3;

let pass = 0, fail = 0;
const failures = [];

function ok(cond, name, detail) {
    if (cond) { pass++; console.log('  ✓ ' + name); }
    else { fail++; failures.push(name + (detail ? ' | ' + detail : '')); console.log('  ✗ ' + name + (detail ? ' | ' + detail : '')); }
}

console.log('=========== 引擎 v2 测试 ===========\n');

// ---- 1. 基础初始化 ----
console.log('[1] 初始化');
{
    const e = new Engine();
    ok(e.grid.length === GRID, '网格行数 = ' + GRID);
    ok(e.grid[0].length === GRID, '网格列数 = ' + GRID);
    ok(e._findMatches().length === 0, '无初始三连');
    ok(e._hasPossibleMove(), '存在可行走法');
    ok(e.state === ST.IDLE, '初始状态 IDLE');
    ok(e.levelIndex === 0, '初始关卡 = 1');
    ok(e.moves === LEVELS[0].moves, '步数与关卡配置一致');
    ok(e.target === LEVELS[0].target, '目标分与关卡配置一致');
}

// ---- 2. 关卡配置 ----
console.log('\n[2] 关卡系统');
{
    ok(LEVELS.length >= 5, '关卡数 >= 5，实际 ' + LEVELS.length);
    let mono = true;
    for (let i = 1; i < LEVELS.length; i++) {
        if (LEVELS[i].target <= LEVELS[i - 1].target) mono = false;
    }
    ok(mono, '目标分逐关递增');

    const e = new Engine();
    ok(e.hasNextLevel(), '第1关有下一关');
    const okNext = e.nextLevel();
    ok(okNext === true, 'nextLevel 返回 true');
    ok(e.levelIndex === 1, '关卡索引变为 1');
    ok(e.score === 0, '新关卡分数归零');

    // 跳到最后一关
    while (e.hasNextLevel()) e.nextLevel();
    ok(!e.hasNextLevel(), '最后一关无下一关');
    ok(e.nextLevel() === false, '最后一关 nextLevel 返回 false');
}

// ---- 3. 连击倍率 ----
console.log('\n[3] 连击倍率');
{
    let lastGain = 0, lastCombo = 0;
    const e = new Engine();
    e.onScore = function (score, gain, combo) { lastGain = gain; lastCombo = combo; };

    // 构造横向三连：连续三格同色（不能有间隔）
    e.grid[0][0] = 2; e.grid[0][1] = 2; e.grid[0][2] = 2;
    e.grid[0][3] = 1; e.grid[0][4] = 3;
    e.state = ST.CHECK;

    const m0 = e._findMatches();
    ok(m0.length >= 3, '构造出至少 3 格匹配，实际 ' + m0.length);

    const r1 = e.processMatches();
    ok(r1.count >= 3, '首次匹配 >= 3 格，实际 ' + r1.count);
    ok(r1.combo === 1, '首次 combo = 1');
    ok(r1.gain === r1.count * 10, '首击无倍率，gain=' + r1.gain);

    // 模拟第二次连锁：在下方另起一行构造
    e.pendingClear = [];
    e.grid[2][0] = 4; e.grid[2][1] = 4; e.grid[2][2] = 4;
    e.state = ST.CHECK;
    const r2 = e.processMatches();
    ok(r2.count >= 3, '第二击匹配 >= 3 格，实际 ' + r2.count);
    ok(r2.combo === 2, '第二次 combo = 2');
    ok(r2.gain === r2.count * 10 * 2, '第二击 x2，gain=' + r2.gain);
}

// ---- 4. 提示系统 ----
console.log('\n[4] 提示系统');
{
    const e = new Engine();
    const hint = e.findHint();
    ok(hint !== null, '能找出提示走法');
    if (hint) {
        ok(e._adjacent(hint.r1, hint.c1, hint.r2, hint.c2), '提示的两格相邻');
        // 验证提示真的能消
        e._swapData(hint.r1, hint.c1, hint.r2, hint.c2);
        const m = e._findMatches().length;
        e._swapData(hint.r1, hint.c1, hint.r2, hint.c2);
        ok(m > 0, '提示走法确实能消除，消除 ' + m + ' 格');
    }
}

// ---- 5. 统计 ----
console.log('\n[5] 统计');
{
    const e = new Engine();
    const s = e.getStats();
    ok(typeof s.score === 'number', 'stats.score 是数字');
    ok(s.level === 1, 'stats.level = 1');
    ok(s.levelTotal === LEVELS.length, 'stats.levelTotal 正确');
    ok(s.comboMax === 0, '初始最大连击 0');
    ok(typeof s.seconds === 'number', 'stats.seconds 存在');
}

// ---- 6. 完整消除循环 ----
console.log('\n[6] 完整消除循环');
{
    const e = new Engine();
    let guard = 0;
    let didSwap = false;

    while (guard < 200 && !didSwap) {
        const hint = e.findHint();
        if (!hint) break;
        const before = e.score;
        e.trySwap(hint.r1, hint.c1, hint.r2, hint.c2);
        if (e.state === ST.SWAP) {
            const valid = e.finishSwap();
            if (valid) {
                didSwap = true;
                ok(e.moves === LEVELS[0].moves - 1, '有效交换后步数 -1，当前 ' + e.moves);
                ok(e.state === ST.CHECK, '进入 CHECK 状态');

                // 走完整流程
                e.processMatches();
                ok(e.state === ST.REMOVE, '进入 REMOVE');
                e.finishRemove();
                ok(e.state === ST.FALL, '进入 FALL');
                e.finishFall();
                ok(e.state === ST.SPAWN, '进入 SPAWN');
                e.finishSpawn();
                ok(e.score > before, '分数增加：' + before + ' -> ' + e.score);
            }
        }
        guard++;
    }
    ok(didSwap, '完成了一次有效交换');
}

// ---- 7. 死局重排 ----
console.log('\n[7] 死局重排');
{
    const e = new Engine();
    // 制造死局：填成棋盘格但无三连
    let v = 0;
    for (let r = 0; r < GRID; r++) {
        for (let c = 0; c < GRID; c++) {
            e.grid[r][c] = (r * 2 + c) % TYPES;
        }
    }
    const before = JSON.stringify(e.grid);
    e.shuffle();
    const after = JSON.stringify(e.grid);
    ok(e._findMatches().length === 0, '重排后无初始三连');
    ok(e._hasPossibleMove(), '重排后存在可行走法');
}

// ---- 8. 加步数 ----
console.log('\n[8] 加步数');
{
    const e = new Engine();
    const m0 = e.moves;
    e.addMoves(5);
    ok(e.moves === m0 + 5, '加 5 步生效：' + m0 + ' -> ' + e.moves);
}

// ---- 9. 重置 ----
console.log('\n[9] 重置');
{
    const e = new Engine();
    e.score = 999;
    e.levelIndex = 3;
    e.reset();
    ok(e.score === 0, '重置后分数归零');
    ok(e.levelIndex === 0, '重置后回到第 1 关');
    ok(e._findMatches().length === 0, '重置后无初始三连');
}

// ---- 10. 边界 ----
console.log('\n[10] 边界');
{
    const e = new Engine();
    ok(e.at(-1, 0) === -1, '越界返回 -1');
    ok(e.at(GRID, 0) === -1, '越界返回 -1 (行)');
    ok(!e._adjacent(0, 0, 0, 0), '同一格不相邻');
    ok(!e._adjacent(0, 0, 2, 2), '斜向不相邻');
    ok(e._adjacent(0, 0, 0, 1), '横向相邻');
    ok(e._adjacent(0, 0, 1, 0), '纵向相邻');
    const okSwap = e.trySwap(0, 0, 5, 5);
    ok(okSwap === false, '非相邻交换被拒绝');
}

// ---- 汇总 ----
console.log('\n========================================');
console.log('通过: ' + pass + '  失败: ' + fail);
if (fail > 0) {
    console.log('\n失败项：');
    failures.forEach(function (f) { console.log('  - ' + f); });
    process.exit(1);
} else {
    console.log('全部通过 ✓');
}