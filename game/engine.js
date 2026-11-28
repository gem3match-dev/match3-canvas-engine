/**
 * 三消游戏增强引擎 v2
 * 在基础消除之上增加：关卡系统、多目标、连击倍率、提示系统、统计数据
 */

const GRID = 8;
const TYPES = 6;

const ST = {
    IDLE: 'IDLE',
    SWAP: 'SWAP',
    CHECK: 'CHECK',
    REMOVE: 'REMOVE',
    FALL: 'FALL',
    SPAWN: 'SPAWN',
    OVER: 'OVER',
};

/**
 * 关卡配置表
 * moves: 步数  target: 目标分数  types: 颜色数（越小越简单）
 */
const LEVELS = [
    { id: 1, moves: 30, target: 500,  types: 5, name: '初识宝石' },
    { id: 2, moves: 30, target: 800,  types: 5, name: '颜色渐多' },
    { id: 3, moves: 28, target: 1200, types: 6, name: '六色挑战' },
    { id: 4, moves: 26, target: 1600, types: 6, name: '步数收紧' },
    { id: 5, moves: 25, target: 2000, types: 6, name: '连锁入门' },
    { id: 6, moves: 24, target: 2500, types: 6, name: '步步为营' },
    { id: 7, moves: 22, target: 3000, types: 6, name: '高手之路' },
    { id: 8, moves: 20, target: 3600, types: 6, name: '极限挑战' },
];

class Match3 {
    /**
     * @param {Function} onScore  得分变化回调 (score, delta, combo)
     * @param {Function} onMoves  步数变化回调 (moves)
     * @param {Function} onState  状态变化回调 (state)
     * @param {Function} onLevel  关卡变化回调 (levelInfo)
     */
    constructor(onScore, onMoves, onState, onLevel) {
        this.grid = [];
        this.score = 0;
        this.moves = 30;
        this.target = 500;
        this.levelIndex = 0;
        this.typeCount = 5;
        this.state = ST.IDLE;

        this.comboCount = 0;
        this.maxCombo = 0;
        this.matchCount = 0;
        this.swapCount = 0;
        this.startTime = 0;

        this.onScore = onScore || function () {};
        this.onMoves = onMoves || function () {};
        this.onState = onState || function () {};
        this.onLevel = onLevel || function () {};

        // 待消除的坐标集合
        this.pendingClear = [];
        // 待下落的移动指令
        this.fallMoves = [];
        // 待补充的位置
        this.spawnSlots = [];

        this._applyLevel(0);
        this._init();
    }

    // ---------- 关卡 ----------

    _applyLevel(index) {
        const lv = LEVELS[Math.min(index, LEVELS.length - 1)];
        this.levelIndex = Math.min(index, LEVELS.length - 1);
        this.moves = lv.moves;
        this.target = lv.target;
        this.typeCount = lv.types;
        this.levelName = lv.name;
        if (this.onLevel) {
            this.onLevel({
                id: lv.id,
                name: lv.name,
                target: lv.target,
                moves: lv.moves,
                index: index,
                total: LEVELS.length,
            });
        }
    }

    getLevelInfo() {
        return {
            index: this.levelIndex,
            id: LEVELS[this.levelIndex].id,
            name: this.levelName,
            target: this.target,
            total: LEVELS.length,
        };
    }

    hasNextLevel() {
        return this.levelIndex < LEVELS.length - 1;
    }

    nextLevel() {
        if (!this.hasNextLevel()) return false;
        this._applyLevel(this.levelIndex + 1);
        this.score = 0;
        this.comboCount = 0;
        this.matchCount = 0;
        this.swapCount = 0;
        this.pendingClear = [];
        this.fallMoves = [];
        this.spawnSlots = [];
        this._init();
        this.state = ST.IDLE;
        this.startTime = Date.now();
        if (this.onMoves) this.onMoves(this.moves);
        if (this.onScore) this.onScore(this.score, 0, 0);
        return true;
    }

    // ---------- 初始化 ----------

    _init() {
        // 先建空网格，_safeType 需要读取已填充的左侧/上方格子
        this.grid = [];
        for (let r = 0; r < GRID; r++) {
            const row = [];
            for (let c = 0; c < GRID; c++) row.push(-1);
            this.grid.push(row);
        }
        // 再逐格填充，避免出现初始三连
        for (let r = 0; r < GRID; r++) {
            for (let c = 0; c < GRID; c++) {
                this.grid[r][c] = this._safeType(r, c);
            }
        }
        // 保证有可行走法
        let guard = 0;
        while (!this._hasPossibleMove() && guard < 100) {
            this._reshuffleSilent();
            guard++;
        }
        this.startTime = Date.now();
    }

    _safeType(r, c) {
        const exclude = [];
        if (c >= 2) {
            const a = this.grid[r][c - 1];
            const b = this.grid[r][c - 2];
            if (a === b && a >= 0) exclude.push(a);
        }
        if (r >= 2) {
            const a = this.grid[r - 1][c];
            const b = this.grid[r - 2][c];
            if (a === b && a >= 0) exclude.push(a);
        }
        let t;
        let guard = 0;
        do {
            t = Math.floor(Math.random() * this.typeCount);
            guard++;
        } while (exclude.indexOf(t) >= 0 && guard < 50);
        return t;
    }

    _reshuffleSilent() {
        const flat = [];
        for (let r = 0; r < GRID; r++) {
            for (let c = 0; c < GRID; c++) {
                flat.push(this.grid[r][c]);
            }
        }
        for (let i = flat.length - 1; i > 0; i--) {
            const j = Math.floor(Math.random() * (i + 1));
            const tmp = flat[i];
            flat[i] = flat[j];
            flat[j] = tmp;
        }
        let k = 0;
        for (let r = 0; r < GRID; r++) {
            for (let c = 0; c < GRID; c++) {
                this.grid[r][c] = flat[k++];
            }
        }
        // 若有初始三连，重复
        if (this._findMatches().length > 0) {
            this._reshuffleSilent();
        }
    }

    // ---------- 基础查询 ----------

    at(r, c) {
        if (r < 0 || r >= GRID || c < 0 || c >= GRID) return -1;
        return this.grid[r][c];
    }

    isIdle() { return this.state === ST.IDLE; }
    isOver() { return this.state === ST.OVER; }

    _adjacent(r1, c1, r2, c2) {
        const dr = Math.abs(r1 - r2);
        const dc = Math.abs(c1 - c2);
        return (dr === 1 && dc === 0) || (dr === 0 && dc === 1);
    }

    // ---------- 交换 ----------

    trySwap(r1, c1, r2, c2) {
        if (this.state !== ST.IDLE) return false;
        if (!this._adjacent(r1, c1, r2, c2)) return false;
        if (r1 < 0 || r1 >= GRID || c1 < 0 || c1 >= GRID) return false;
        if (r2 < 0 || r2 >= GRID || c2 < 0 || c2 >= GRID) return false;

        this._swapData(r1, c1, r2, c2);
        this.pendingSwap = { r1, c1, r2, c2 };
        this.state = ST.SWAP;
        if (this.onState) this.onState(this.state);
        return true;
    }

    _swapData(r1, c1, r2, c2) {
        const t = this.grid[r1][c1];
        this.grid[r1][c1] = this.grid[r2][c2];
        this.grid[r2][c2] = t;
    }

    /** 交换动画结束后调用 */
    finishSwap() {
        const m = this._findMatches();
        if (m.length === 0) {
            // 无效交换，换回
            const s = this.pendingSwap;
            if (s) this._swapData(s.r1, s.c1, s.r2, s.c2);
            this.pendingSwap = null;
            this.state = ST.IDLE;
            if (this.onState) this.onState(this.state);
            return false;
        }
        this.swapCount++;
        this.moves--;
        if (this.onMoves) this.onMoves(this.moves);
        this.comboCount = 0;
        this.pendingSwap = null;
        this.state = ST.CHECK;
        if (this.onState) this.onState(this.state);
        return true;
    }

    // ---------- 匹配检测 ----------

    _findMatches() {
        const marked = [];
        for (let r = 0; r < GRID; r++) marked.push(new Array(GRID).fill(false));

        // 横向
        for (let r = 0; r < GRID; r++) {
            let run = 1;
            for (let c = 1; c <= GRID; c++) {
                const same = c < GRID && this.grid[r][c] >= 0 && this.grid[r][c] === this.grid[r][c - 1];
                if (same) {
                    run++;
                } else {
                    if (run >= 3 && this.grid[r][c - 1] >= 0) {
                        for (let k = c - run; k < c; k++) marked[r][k] = true;
                    }
                    run = 1;
                }
            }
        }

        // 纵向
        for (let c = 0; c < GRID; c++) {
            let run = 1;
            for (let r = 1; r <= GRID; r++) {
                const same = r < GRID && this.grid[r][c] >= 0 && this.grid[r][c] === this.grid[r - 1][c];
                if (same) {
                    run++;
                } else {
                    if (run >= 3 && this.grid[r - 1][c] >= 0) {
                        for (let k = r - run; k < r; k++) marked[k][c] = true;
                    }
                    run = 1;
                }
            }
        }

        const out = [];
        for (let r = 0; r < GRID; r++) {
            for (let c = 0; c < GRID; c++) {
                if (marked[r][c]) out.push({ r: r, c: c });
            }
        }
        return out;
    }

    /** 计算当前分数与消除集合，供渲染层取用 */
    processMatches() {
        const matches = this._findMatches();
        if (matches.length === 0) {
            this._checkEnd();
            return { count: 0, gain: 0, combo: 0 };
        }

        this.comboCount++;
        if (this.comboCount > this.maxCombo) this.maxCombo = this.comboCount;
        this.matchCount += matches.length;

        // 基础分：每格 10 分
        let base = matches.length * 10;
        // 连锁倍率：第 2 次连锁 x2，第 3 次 x3，最高 x5
        const mult = Math.min(this.comboCount, 5);
        let gain = base * mult;

        this.score += gain;
        this.pendingClear = matches;

        if (this.onScore) this.onScore(this.score, gain, this.comboCount);
        this.state = ST.REMOVE;
        if (this.onState) this.onState(this.state);

        return { count: matches.length, gain: gain, combo: this.comboCount };
    }

    /** 消除动画结束后清空格子 */
    finishRemove() {
        for (let i = 0; i < this.pendingClear.length; i++) {
            const p = this.pendingClear[i];
            this.grid[p.r][p.c] = -1;
        }
        this.pendingClear = [];
        this._computeFall();
        this.state = ST.FALL;
        if (this.onState) this.onState(this.state);
    }

    // ---------- 下落 ----------

    _computeFall() {
        this.fallMoves = [];
        this.spawnSlots = [];

        for (let c = 0; c < GRID; c++) {
            // 从底部往上收集非空格子
            let writeRow = GRID - 1;
            for (let r = GRID - 1; r >= 0; r--) {
                if (this.grid[r][c] >= 0) {
                    if (writeRow !== r) {
                        this.grid[writeRow][c] = this.grid[r][c];
                        this.grid[r][c] = -1;
                        this.fallMoves.push({ fromR: r, toR: writeRow, c: c });
                    }
                    writeRow--;
                }
            }
            // 剩余空位需要补充
            for (let r = writeRow; r >= 0; r--) {
                this.spawnSlots.push({ r: r, c: c });
            }
        }
    }

    finishFall() {
        // 补充新宝石
        for (let i = 0; i < this.spawnSlots.length; i++) {
            const s = this.spawnSlots[i];
            this.grid[s.r][s.c] = Math.floor(Math.random() * this.typeCount);
        }
        this.spawnSlots = [];
        this.state = ST.SPAWN;
        if (this.onState) this.onState(this.state);
    }

    finishSpawn() {
        // 补充后再次检测连锁
        const m = this._findMatches();
        if (m.length > 0) {
            this.state = ST.CHECK;
            if (this.onState) this.onState(this.state);
        } else {
            this.comboCount = 0;
            this._checkEnd();
        }
    }

    // ---------- 结束判定 ----------

    _checkEnd() {
        if (this.score >= this.target) {
            this.state = ST.OVER;
            this.win = true;
            if (this.onState) this.onState(this.state);
            return;
        }
        if (this.moves <= 0) {
            this.state = ST.OVER;
            this.win = false;
            if (this.onState) this.onState(this.state);
            return;
        }
        // 死局重排
        if (!this._hasPossibleMove()) {
            this.shuffle();
            return;
        }
        this.state = ST.IDLE;
        if (this.onState) this.onState(this.state);
    }

    _hasPossibleMove() {
        for (let r = 0; r < GRID; r++) {
            for (let c = 0; c < GRID; c++) {
                // 右交换
                if (c + 1 < GRID) {
                    this._swapData(r, c, r, c + 1);
                    const m1 = this._findMatches().length > 0;
                    this._swapData(r, c, r, c + 1);
                    if (m1) return true;
                }
                // 下交换
                if (r + 1 < GRID) {
                    this._swapData(r, c, r + 1, c);
                    const m2 = this._findMatches().length > 0;
                    this._swapData(r, c, r + 1, c);
                    if (m2) return true;
                }
            }
        }
        return false;
    }

    /** 找出一个可行走法，用于提示 */
    findHint() {
        for (let r = 0; r < GRID; r++) {
            for (let c = 0; c < GRID; c++) {
                if (c + 1 < GRID) {
                    this._swapData(r, c, r, c + 1);
                    const ok1 = this._findMatches().length > 0;
                    this._swapData(r, c, r, c + 1);
                    if (ok1) return { r1: r, c1: c, r2: r, c2: c + 1 };
                }
                if (r + 1 < GRID) {
                    this._swapData(r, c, r + 1, c);
                    const ok2 = this._findMatches().length > 0;
                    this._swapData(r, c, r + 1, c);
                    if (ok2) return { r1: r, c1: c, r2: r + 1, c2: c };
                }
            }
        }
        return null;
    }

    shuffle() {
        this._reshuffleSilent();
        let guard = 0;
        while (!this._hasPossibleMove() && guard < 100) {
            this._reshuffleSilent();
            guard++;
        }
        this.state = ST.IDLE;
        this.comboCount = 0;
        if (this.onState) this.onState(this.state);
    }

    addMoves(n) {
        this.moves += n;
        if (this.onMoves) this.onMoves(this.moves);
        if (this.state === ST.OVER) {
            this.win = false;
            this.state = ST.IDLE;
            if (this.onState) this.onState(this.state);
        }
    }

    getStats() {
        const elapsed = this.startTime ? Math.floor((Date.now() - this.startTime) / 1000) : 0;
        return {
            score: this.score,
            moves: this.moves,
            target: this.target,
            comboMax: this.maxCombo,
            matchTotal: this.matchCount,
            swapTotal: this.swapCount,
            seconds: elapsed,
            level: this.levelIndex + 1,
            levelTotal: LEVELS.length,
        };
    }

    reset() {
        this._applyLevel(0);
        this.score = 0;
        this.comboCount = 0;
        this.maxCombo = 0;
        this.matchCount = 0;
        this.swapCount = 0;
        this.pendingClear = [];
        this.fallMoves = [];
        this.spawnSlots = [];
        this._init();
        this.state = ST.IDLE;
        if (this.onMoves) this.onMoves(this.moves);
        if (this.onScore) this.onScore(this.score, 0, 0);
        if (this.onState) this.onState(this.state);
    }
}

module.exports = {
    GRID: GRID,
    TYPES: TYPES,
    ST: ST,
    LEVELS: LEVELS,
    Match3: Match3,
};