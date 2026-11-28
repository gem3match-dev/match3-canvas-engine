/**
 * 游戏主入口 v2
 * Canvas 渲染 + 触摸交互 + 粒子特效 + 关卡系统 + 激励视频广告
 */

const Match3Module = require('./game/engine.js');
const GRID = Match3Module.GRID;
const TYPES = Match3Module.TYPES;
const ST = Match3Module.ST;
const LEVELS = Match3Module.LEVELS;
const Match3 = Match3Module.Match3;

// 宝石配色（柔和、区分度高）
const PALETTE = [
    '#FF6B6B', // 红
    '#4ECDC4', // 青
    '#FFD93D', // 黄
    '#6BCB77', // 绿
    '#9B8CF8', // 紫
    '#FF9F45', // 橙
];

// UI 配色
const UI = {
    bgTop: '#1a1f35',
    bgBottom: '#0f1320',
    panel: 'rgba(255,255,255,0.06)',
    text: '#e8ecf5',
    textDim: '#8a93a8',
    accent: '#5b7cfa',
    gold: '#ffd93d',
    danger: '#ff6b6b',
};

let canvas, ctx;
let engine;
let cell = 0;
let originX = 0, originY = 0;
let selected = null;
let animFrame = null;
let gamePhase = 'menu';     // menu | play | over
let overResult = '';
let winFlag = false;

// 布局尺寸
let W = 0, H = 0;
let dpr = 1;

// 动画状态
let swapAnim = null;         // { r1,c1,r2,c2, t }
let clearAnim = null;        // { cells, t }
let fallAnim = null;         // { moves, t }
let hintAnim = 0;            // 提示闪烁计时
let hintCells = null;

// 连击显示
let comboText = null;        // { text, t, gain }

// 粒子系统
const particles = [];

// 分数滚动显示
let displayScore = 0;

// 计时
let hintTimer = 0;
let lastTick = 0;

// 统计
let stats = {
    gamesPlayed: 0,
    totalScore: 0,
    bestCombo: 0,
    bestScore: 0,
};

/* ==================== 激励视频广告 ==================== */
// 发布前需替换为真实广告位 ID
const REWARDED_AD_ID = 'PLACEHOLDER_REWARDED_AD_ID';

let rewardedAd = null;
let adCreating = false;

function initAd() {
    if (typeof wx === 'undefined' || !wx.createRewardedVideoAd) return;
    if (rewardedAd || adCreating) return;
    adCreating = true;
    try {
        rewardedAd = wx.createRewardedVideoAd({ adUnitId: REWARDED_AD_ID });
        rewardedAd.onError(function (err) {
            console.warn('[ad] error', err);
            adCreating = false;
        });
        adCreating = false;
    } catch (e) {
        adCreating = false;
        console.warn('[ad] create failed', e);
    }
}

function showRewardedAd(rewardCb) {
    if (!rewardedAd) {
        initAd();
    }
    if (!rewardedAd) {
        // 广告不可用时不发奖
        return false;
    }
    let rewarded = false;
    const onClose = function (res) {
        rewardedAd.offClose(onClose);
        if (res && res.isEnded) {
            rewarded = true;
            if (rewardCb) rewardCb();
        }
    };
    rewardedAd.onClose(onClose);
    rewardedAd.load().then(function () {
        return rewardedAd.show();
    }).catch(function (err) {
        console.warn('[ad] show failed', err);
        rewardedAd.load().then(function () {
            return rewardedAd.show();
        }).catch(function () {});
    });
    return true;
}

/* ==================== 尺寸计算 ==================== */

function computeLayout() {
    const sysInfo = (typeof wx !== 'undefined' && wx.getSystemInfoSync)
        ? wx.getSystemInfoSync()
        : { windowWidth: 375, windowHeight: 667, pixelRatio: 2 };

    W = sysInfo.windowWidth;
    H = sysInfo.windowHeight;
    dpr = sysInfo.pixelRatio || 1;

    if (canvas) {
        canvas.width = W * dpr;
        canvas.height = H * dpr;
        if (ctx && ctx.setTransform) {
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        } else if (ctx && ctx.scale) {
            ctx.scale(dpr, dpr);
        }
    }

    // 棋盘区域：顶部留 130，底部留 90
    const topBar = 130;
    const bottomBar = 90;
    const availW = W - 24;
    const availH = H - topBar - bottomBar;
    cell = Math.floor(Math.min(availW / GRID, availH / GRID));
    const boardW = cell * GRID;
    const boardH = cell * GRID;
    originX = Math.floor((W - boardW) / 2);
    originY = topBar + Math.floor((availH - boardH) / 2);
}

/* ==================== 渲染基础 ==================== */

function clear() {
    const grad = ctx.createLinearGradient(0, 0, 0, H);
    grad.addColorStop(0, UI.bgTop);
    grad.addColorStop(1, UI.bgBottom);
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, W, H);
}

function roundRect(x, y, w, h, r) {
    if (w < 2 * r) r = w / 2;
    if (h < 2 * r) r = h / 2;
    if (r < 0) r = 0;
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
}

function lighten(hex, amt) {
    const n = parseInt(hex.slice(1), 16);
    let r = (n >> 16) & 255;
    let g = (n >> 8) & 255;
    let b = n & 255;
    r = Math.min(255, Math.round(r + (255 - r) * amt));
    g = Math.min(255, Math.round(g + (255 - g) * amt));
    b = Math.min(255, Math.round(b + (255 - b) * amt));
    return 'rgb(' + r + ',' + g + ',' + b + ')';
}

function darken(hex, amt) {
    const n = parseInt(hex.slice(1), 16);
    let r = (n >> 16) & 255;
    let g = (n >> 8) & 255;
    let b = n & 255;
    r = Math.max(0, Math.round(r * (1 - amt)));
    g = Math.max(0, Math.round(g * (1 - amt)));
    b = Math.max(0, Math.round(b * (1 - amt)));
    return 'rgb(' + r + ',' + g + ',' + b + ')';
}

/* ==================== 绘制游戏元素 ==================== */

function drawGem(cx, cy, size, type, alpha, scale) {
    if (type < 0) return;
    const s = size * (scale === undefined ? 1 : scale);
    const radius = Math.max(2, s * 0.22);
    const color = PALETTE[type % PALETTE.length];

    ctx.save();
    if (alpha !== undefined && alpha < 1) ctx.globalAlpha = alpha;

    // 阴影
    ctx.shadowColor = 'rgba(0,0,0,0.35)';
    ctx.shadowBlur = s * 0.15;
    ctx.shadowOffsetY = s * 0.04;

    // 主体
    roundRect(cx - s / 2, cy - s / 2, s, s, radius);
    const grad = ctx.createLinearGradient(cx - s / 2, cy - s / 2, cx + s / 2, cy + s / 2);
    grad.addColorStop(0, lighten(color, 0.35));
    grad.addColorStop(0.5, color);
    grad.addColorStop(1, darken(color, 0.25));
    ctx.fillStyle = grad;
    ctx.fill();

    ctx.shadowColor = 'transparent';

    // 高光
    ctx.globalAlpha = (alpha === undefined ? 1 : alpha) * 0.75;
    roundRect(cx - s * 0.30, cy - s * 0.32, s * 0.26, s * 0.20, radius * 0.5);
    ctx.fillStyle = 'rgba(255,255,255,0.85)';
    ctx.fill();

    ctx.restore();
}

function drawTopBar() {
    // 半透明面板
    ctx.fillStyle = UI.panel;
    roundRect(12, 12, W - 24, 100, 16);
    ctx.fill();

    // 关卡
    ctx.fillStyle = UI.textDim;
    ctx.font = '12px sans-serif';
    ctx.textAlign = 'left';
    const lv = engine.getLevelInfo();
    ctx.fillText('第 ' + lv.id + ' 关', 28, 38);

    ctx.fillStyle = UI.text;
    ctx.font = 'bold 16px sans-serif';
    ctx.fillText(lv.name, 28, 60);

    // 分数（居中大字）
    ctx.textAlign = 'center';
    ctx.fillStyle = UI.textDim;
    ctx.font = '12px sans-serif';
    ctx.fillText('分数', W / 2, 32);

    ctx.fillStyle = UI.gold;
    ctx.font = 'bold 32px sans-serif';
    ctx.fillText(String(Math.floor(displayScore)), W / 2, 66);

    ctx.fillStyle = UI.textDim;
    ctx.font = '12px sans-serif';
    ctx.fillText('/ ' + lv.target, W / 2, 86);

    // 进度条
    const barW = W - 56;
    const barX = 28;
    const barY = 96;
    const barH = 6;
    ctx.fillStyle = 'rgba(255,255,255,0.12)';
    roundRect(barX, barY, barW, barH, 3);
    ctx.fill();

    const ratio = Math.min(1, engine.score / engine.target);
    if (ratio > 0) {
        ctx.fillStyle = ratio >= 1 ? '#6BCB77' : UI.accent;
        roundRect(barX, barY, Math.max(4, barW * ratio), barH, 3);
        ctx.fill();
    }

    // 步数
    ctx.textAlign = 'right';
    ctx.fillStyle = UI.textDim;
    ctx.font = '12px sans-serif';
    ctx.fillText('剩余步数', W - 28, 38);

    ctx.fillStyle = engine.moves <= 5 ? UI.danger : UI.text;
    ctx.font = 'bold 28px sans-serif';
    ctx.fillText(String(engine.moves), W - 28, 70);
}

function drawGridBg() {
    const boardW = cell * GRID;
    ctx.fillStyle = 'rgba(255,255,255,0.03)';
    roundRect(originX - 6, originY - 6, boardW + 12, boardW + 12, 14);
    ctx.fill();

    for (let r = 0; r < GRID; r++) {
        for (let c = 0; c < GRID; c++) {
            const x = originX + c * cell;
            const y = originY + r * cell;
            ctx.fillStyle = (r + c) % 2 === 0
                ? 'rgba(255,255,255,0.04)'
                : 'rgba(255,255,255,0.015)';
            roundRect(x + 2, y + 2, cell - 4, cell - 4, 6);
            ctx.fill();
        }
    }
}

function drawBoard() {
    if (!engine) return;

    for (let r = 0; r < GRID; r++) {
        for (let c = 0; c < GRID; c++) {
            let t = engine.grid[r][c];
            let cx = originX + c * cell + cell / 2;
            let cy = originY + r * cell + cell / 2;
            let alpha = 1;
            let scale = 1;

            // 交换动画
            if (swapAnim && swapAnim.active) {
                const p = swapAnim.t;
                if (r === swapAnim.r1 && c === swapAnim.c1) {
                    cx += (swapAnim.r2 - swapAnim.r1 === 0 ? (swapAnim.c2 - swapAnim.c1) * cell * p : 0);
                    cy += (swapAnim.r2 - swapAnim.r1 !== 0 ? (swapAnim.r2 - swapAnim.r1) * cell * p : 0);
                } else if (r === swapAnim.r2 && c === swapAnim.c2) {
                    cx += (swapAnim.r1 - swapAnim.r2 !== 0 || swapAnim.c1 - swapAnim.c2 !== 0
                        ? (swapAnim.c1 - swapAnim.c2) * cell * p : 0);
                    cy += (swapAnim.r1 - swapAnim.r2 !== 0
                        ? (swapAnim.r1 - swapAnim.r2) * cell * p : 0);
                }
            }

            // 消除动画
            if (clearAnim && clearAnim.active) {
                let hit = false;
                for (let i = 0; i < clearAnim.cells.length; i++) {
                    const cc = clearAnim.cells[i];
                    if (cc.r === r && cc.c === c) { hit = true; break; }
                }
                if (hit) {
                    alpha = 1 - clearAnim.t;
                    scale = 1 + clearAnim.t * 0.4;
                }
            }

            // 下落动画
            if (fallAnim && fallAnim.active) {
                for (let i = 0; i < fallAnim.moves.length; i++) {
                    const mv = fallAnim.moves[i];
                    if (mv.toR === r && mv.c === c) {
                        const fromY = originY + mv.fromR * cell + cell / 2;
                        const toY = originY + mv.toR * cell + cell / 2;
                        cy = fromY + (toY - fromY) * fallAnim.t;
                        break;
                    }
                }
            }

            // 选中高亮
            if (selected && selected.r === r && selected.c === c) {
                ctx.save();
                ctx.strokeStyle = UI.accent;
                ctx.lineWidth = 3;
                roundRect(cx - cell / 2 + 3, cy - cell / 2 + 3, cell - 6, cell - 6, 8);
                ctx.stroke();
                ctx.restore();
            }

            // 提示闪烁
            if (hintCells && hintCells.length) {
                for (let i = 0; i < hintCells.length; i++) {
                    const hc = hintCells[i];
                    if (hc.r === r && hc.c === c) {
                        const glow = 0.35 + 0.35 * Math.sin(hintAnim * 6);
                        ctx.save();
                        ctx.globalAlpha = glow;
                        ctx.fillStyle = UI.gold;
                        roundRect(cx - cell / 2 + 2, cy - cell / 2 + 2, cell - 4, cell - 4, 8);
                        ctx.fill();
                        ctx.restore();
                    }
                }
            }

            drawGem(cx, cy, cell * 0.82, t, alpha, scale);
        }
    }
}

function drawParticles() {
    for (let i = particles.length - 1; i >= 0; i--) {
        const p = particles[i];
        p.x += p.vx;
        p.y += p.vy;
        p.vy += 0.35;
        p.life -= 0.025;
        if (p.life <= 0) {
            particles.splice(i, 1);
            continue;
        }
        ctx.save();
        ctx.globalAlpha = Math.max(0, p.life);
        ctx.fillStyle = p.color;
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.size, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
    }
}

function spawnParticles(r, c, type) {
    const cx = originX + c * cell + cell / 2;
    const cy = originY + r * cell + cell / 2;
    const color = PALETTE[type % PALETTE.length];
    const n = 6;
    for (let i = 0; i < n; i++) {
        const ang = (Math.PI * 2 / n) * i + Math.random() * 0.6;
        const spd = 1.5 + Math.random() * 2.5;
        particles.push({
            x: cx,
            y: cy,
            vx: Math.cos(ang) * spd,
            vy: Math.sin(ang) * spd - 1.5,
            size: 2 + Math.random() * 3,
            color: color,
            life: 1,
        });
    }
}

function drawComboText() {
    if (!comboText || comboText.t <= 0) return;
    const p = 1 - comboText.t;
    const alpha = comboText.t > 0.7 ? (1 - comboText.t) / 0.3 : comboText.t / 0.7;
    const y = H * 0.35 - p * 40;

    ctx.save();
    ctx.globalAlpha = Math.max(0, Math.min(1, alpha));
    ctx.textAlign = 'center';
    ctx.fillStyle = UI.gold;
    ctx.font = 'bold 30px sans-serif';
    ctx.shadowColor = 'rgba(0,0,0,0.6)';
    ctx.shadowBlur = 8;
    ctx.fillText(comboText.text, W / 2, y);
    ctx.font = 'bold 16px sans-serif';
    ctx.fillStyle = '#fff';
    ctx.fillText(comboText.sub, W / 2, y + 26);
    ctx.restore();
}

/* ==================== 界面绘制 ==================== */

function drawMenu() {
    clear();

    ctx.textAlign = 'center';

    // 标题
    ctx.fillStyle = UI.text;
    ctx.font = 'bold 42px sans-serif';
    ctx.fillText('宝石三连', W / 2, H * 0.28);

    ctx.fillStyle = UI.textDim;
    ctx.font = '14px sans-serif';
    ctx.fillText('交换相邻宝石，三个相连即可消除', W / 2, H * 0.33);

    // 装饰宝石
    const decoY = H * 0.44;
    for (let i = 0; i < 3; i++) {
        const x = W / 2 - 60 + i * 60;
        drawGem(x, decoY, 42, i, 1, 1);
    }

    // 开始按钮
    const btnW = 200;
    const btnH = 54;
    const btnX = (W - btnW) / 2;
    const btnY = H * 0.58;

    ctx.save();
    ctx.shadowColor = 'rgba(91,124,250,0.5)';
    ctx.shadowBlur = 20;
    roundRect(btnX, btnY, btnW, btnH, 27);
    const g = ctx.createLinearGradient(btnX, btnY, btnX + btnW, btnY + btnH);
    g.addColorStop(0, '#6d8bff');
    g.addColorStop(1, UI.accent);
    ctx.fillStyle = g;
    ctx.fill();
    ctx.restore();

    ctx.fillStyle = '#fff';
    ctx.font = 'bold 20px sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('开始游戏', W / 2, btnY + 35);

    // 最高纪录
    ctx.fillStyle = UI.textDim;
    ctx.font = '13px sans-serif';
    ctx.fillText('最高分 ' + stats.bestScore, W / 2, btnY + 92);

    // 分享给朋友按钮
    const shW = 160, shH = 44;
    const shX = (W - shW) / 2;
    const shY = H * 0.72;
    roundRect(shX, shY, shW, shH, 22);
    ctx.fillStyle = 'rgba(91,124,250,0.15)';
    ctx.fill();
    ctx.strokeStyle = UI.accent;
    ctx.lineWidth = 1.5;
    ctx.stroke();
    ctx.fillStyle = UI.accent;
    ctx.font = '15px sans-serif';
    ctx.fillText('分享给朋友', W / 2, shY + 28);

    // 获取完整源码按钮
    const srW = 160, srH = 44;
    const srX = (W - srW) / 2;
    const srY = H * 0.80;
    roundRect(srX, srY, srW, srH, 22);
    ctx.fillStyle = 'rgba(91,124,250,0.15)';
    ctx.fill();
    ctx.strokeStyle = UI.accent;
    ctx.lineWidth = 1.5;
    ctx.stroke();
    ctx.fillStyle = UI.accent;
    ctx.font = '15px sans-serif';
    ctx.fillText('获取完整源码', W / 2, srY + 28);
}

function drawOver() {
    drawGridBg();
    drawBoard();

    // 半透明遮罩
    ctx.fillStyle = 'rgba(10,13,22,0.88)';
    ctx.fillRect(0, 0, W, H);

    ctx.textAlign = 'center';

    // 结果标题
    ctx.fillStyle = winFlag ? '#6BCB77' : UI.danger;
    ctx.font = 'bold 34px sans-serif';
    ctx.fillText(winFlag ? '通关！' : '步数用尽', W / 2, H * 0.26);

    // 分数
    ctx.fillStyle = UI.textDim;
    ctx.font = '13px sans-serif';
    ctx.fillText('本局得分', W / 2, H * 0.34);

    ctx.fillStyle = UI.gold;
    ctx.font = 'bold 46px sans-serif';
    ctx.fillText(String(engine.score), W / 2, H * 0.41);

    // 详细统计
    const st = engine.getStats();
    const statY = H * 0.47;
    const lineH = 26;

    ctx.font = '13px sans-serif';
    ctx.textAlign = 'left';
    const labelX = W / 2 - 90;
    const valueX = W / 2 + 90;

    const rows = [
        ['目标分数', String(engine.target)],
        ['最高连击', 'x' + st.comboMax],
        ['消除方块', String(st.matchTotal)],
        ['用时', st.seconds + ' 秒'],
    ];
    for (let i = 0; i < rows.length; i++) {
        ctx.fillStyle = UI.textDim;
        ctx.textAlign = 'left';
        ctx.fillText(rows[i][0], labelX, statY + i * lineH);
        ctx.fillStyle = UI.text;
        ctx.textAlign = 'right';
        ctx.fillText(rows[i][1], valueX, statY + i * lineH);
    }

    // 按钮区域
    let btnY = H * 0.68;

    // 失败时提供看广告加步数
    if (!winFlag) {
        const adBtnW = 220;
        const adBtnH = 48;
        const adBtnX = (W - adBtnW) / 2;

        roundRect(adBtnX, btnY, adBtnW, adBtnH, 24);
        ctx.fillStyle = 'rgba(255,217,61,0.15)';
        ctx.fill();
        ctx.strokeStyle = UI.gold;
        ctx.lineWidth = 1.5;
        roundRect(adBtnX, btnY, adBtnW, adBtnH, 24);
        ctx.stroke();

        ctx.fillStyle = UI.gold;
        ctx.font = 'bold 16px sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText('看视频 +5 步', W / 2, btnY + 30);

        btnY += 64;
    }

    // 主按钮
    const btnW = 200;
    const btnH = 50;
    const btnX = (W - btnW) / 2;

    roundRect(btnX, btnY, btnW, btnH, 25);
    const g2 = ctx.createLinearGradient(btnX, btnY, btnX + btnW, btnY + btnH);
    g2.addColorStop(0, '#6d8bff');
    g2.addColorStop(1, UI.accent);
    ctx.fillStyle = g2;
    ctx.fill();

    ctx.fillStyle = '#fff';
    ctx.font = 'bold 18px sans-serif';
    ctx.textAlign = 'center';
    const btnText = (winFlag && engine.hasNextLevel()) ? '下一关' : '再来一局';
    ctx.fillText(btnText, W / 2, btnY + 32);
}

/* ==================== 游戏循环 ==================== */

function advance() {
    if (!engine) return;

    const st = engine.state;

    if (st === ST.SWAP && swapAnim && swapAnim.active) {
        swapAnim.t += 0.10;
        if (swapAnim.t >= 1) {
            swapAnim.t = 1;
            swapAnim.active = false;
            const valid = engine.finishSwap();
            if (!valid) {
                // 无效交换，反向动画
                swapAnim.active = true;
                swapAnim.t = 0;
                swapAnim.reverse = true;
            }
        }
        return;
    }

    if (swapAnim && swapAnim.reverse && swapAnim.active) {
        swapAnim.t += 0.10;
        if (swapAnim.t >= 1) {
            swapAnim.active = false;
            swapAnim.reverse = false;
            selected = null;
        }
        return;
    }

    if (st === ST.CHECK) {
        const r = engine.processMatches();
        if (r.count > 0) {
            // 生成粒子
            for (let i = 0; i < engine.pendingClear.length; i++) {
                const p = engine.pendingClear[i];
                const t = engine.grid[p.r][p.c];
                spawnParticles(p.r, p.c, t);
            }
            // 连击文字
            if (r.combo >= 2) {
                comboText = {
                    text: 'COMBO x' + r.combo,
                    sub: '+' + r.gain,
                    t: 1,
                };
            }
            clearAnim = {
                cells: engine.pendingClear.slice(),
                t: 0,
                active: true,
            };
        }
        return;
    }

    if (st === ST.REMOVE && clearAnim && clearAnim.active) {
        clearAnim.t += 0.12;
        if (clearAnim.t >= 1) {
            clearAnim.active = false;
            engine.finishRemove();
            fallAnim = {
                moves: engine.fallMoves.slice(),
                t: 0,
                active: true,
            };
        }
        return;
    }

    if (st === ST.FALL && fallAnim && fallAnim.active) {
        fallAnim.t += 0.14;
        if (fallAnim.t >= 1) {
            fallAnim.active = false;
            engine.finishFall();
        }
        return;
    }

    if (st === ST.SPAWN) {
        engine.finishSpawn();
        return;
    }

    if (st === ST.OVER) {
        gamePhase = 'over';
        winFlag = !!engine.win;
        stats.gamesPlayed++;
        stats.totalScore += engine.score;
        if (engine.score > stats.bestScore) stats.bestScore = engine.score;
        const s = engine.getStats();
        if (s.comboMax > stats.bestCombo) stats.bestCombo = s.comboMax;
        return;
    }
}

function tick() {
    if (gamePhase === 'play') {
        advance();

        // 分数滚动
        if (displayScore < engine.score) {
            displayScore += Math.max(1, Math.ceil((engine.score - displayScore) * 0.15));
            if (displayScore > engine.score) displayScore = engine.score;
        }

        // 提示计时
        if (engine.isIdle()) {
            hintTimer += 1 / 60;
            if (hintTimer > 6) {
                if (!hintCells) {
                    const h = engine.findHint();
                    if (h) hintCells = [{ r: h.r1, c: h.c1 }, { r: h.r2, c: h.c2 }];
                }
            }
        } else {
            hintTimer = 0;
            hintCells = null;
        }
    }

    // 动画更新
    if (hintAnim !== null) hintAnim += 0.05;
    if (comboText) {
        comboText.t -= 0.012;
        if (comboText.t <= 0) comboText = null;
    }

    // 渲染
    if (gamePhase === 'menu') {
        drawMenu();
    } else if (gamePhase === 'play') {
        clear();
        drawGridBg();
        drawBoard();
        drawParticles();
        drawTopBar();
        drawComboText();
    } else if (gamePhase === 'over') {
        drawOver();
    }

    animFrame = requestAnimationFrame(tick);
}

/* ==================== 触摸交互 ==================== */

function screenToCell(x, y) {
    const c = Math.floor((x - originX) / cell);
    const r = Math.floor((y - originY) / cell);
    if (r < 0 || r >= GRID || c < 0 || c >= GRID) return null;
    return { r: r, c: c };
}

function inRect(x, y, rx, ry, rw, rh) {
    return x >= rx && x <= rx + rw && y >= ry && y <= ry + rh;
}

function onTouch(x, y) {
    if (gamePhase === 'menu') {
        const btnW = 200, btnH = 54;
        const btnX = (W - btnW) / 2;
        const btnY = H * 0.58;
        if (inRect(x, y, btnX, btnY, btnW, btnH)) {
            startGame();
            return;
        }
        // 分享给朋友按钮
        const shW = 160, shH = 44;
        const shX = (W - shW) / 2;
        const shY = H * 0.72;
        if (inRect(x, y, shX, shY, shW, shH)) {
            doShare();
            return;
        }
        // 获取完整源码按钮
        const srW = 160, srH = 44;
        const srX = (W - srW) / 2;
        const srY = H * 0.80;
        if (inRect(x, y, srX, srY, srW, srH)) {
            doSource();
            return;
        }
        return;
    }

    if (gamePhase === 'over') {
        let btnY = H * 0.68;
        if (!winFlag) {
            const adBtnW = 220, adBtnH = 48;
            const adBtnX = (W - adBtnW) / 2;
            if (inRect(x, y, adBtnX, btnY, adBtnW, adBtnH)) {
                showRewardedAd(function () {
                    engine.addMoves(5);
                    gamePhase = 'play';
                });
                return;
            }
            btnY += 64;
        }

        const btnW = 200, btnH = 50;
        const btnX = (W - btnW) / 2;
        if (inRect(x, y, btnX, btnY, btnW, btnH)) {
            if (winFlag && engine.hasNextLevel()) {
                engine.nextLevel();
                displayScore = 0;
                gamePhase = 'play';
            } else {
                startGame();
            }
        }
        return;
    }

    // 游戏进行中
    if (!engine.isIdle() && !(swapAnim && swapAnim.reverse)) return;

    const pos = screenToCell(x, y);
    if (!pos) return;

    hintCells = null;
    hintTimer = 0;

    if (!selected) {
        selected = pos;
        return;
    }

    if (selected.r === pos.r && selected.c === pos.c) {
        selected = null;
        return;
    }

    // 尝试交换
    const ok = engine.trySwap(selected.r, selected.c, pos.r, pos.c);
    if (ok) {
        swapAnim = {
            r1: selected.r,
            c1: selected.c,
            r2: pos.r,
            c2: pos.c,
            t: 0,
            active: true,
            reverse: false,
        };
    } else {
        // 不相邻，改选
        selected = pos;
    }
}

/* ==================== 启动 ==================== */

function startGame() {
    engine.reset();
    selected = null;
    swapAnim = null;
    clearAnim = null;
    fallAnim = null;
    hintCells = null;
    hintTimer = 0;
    comboText = null;
    displayScore = 0;
    particles.length = 0;
    gamePhase = 'play';
}

// 分享给朋友（微信生态裂变获客，无需提审）
function doShare() {
    if (typeof wx !== 'undefined' && wx.shareAppMessage) {
        wx.shareAppMessage({
            title: '宝石三连 · 交换相邻宝石，三个相连就消除，一起来挑战！'
        });
    } else if (typeof wx !== 'undefined' && wx.showToast) {
        wx.showToast({ title: '请在微信中打开分享', icon: 'none' });
    } else {
        console.log('[share] 非微信环境，分享不可用');
    }
}

// 获取完整源码：复制源码介绍页链接（该页公开可读，含真实对局录屏与购买入口）
function doSource() {
    var page = 'https://rentry.org/gem3-match3';
    var text = '宝石三连完整源码 · 1430行纯Canvas零依赖 · ¥19买断\n' + page;
    if (typeof wx !== 'undefined' && wx.setClipboardData) {
        wx.setClipboardData({
            data: text,
            success: function () {
                if (typeof wx !== 'undefined' && wx.showToast) {
                    wx.showToast({ title: '源码介绍页链接已复制', icon: 'none' });
                }
            }
        });
    } else {
        console.log('[source]', page);
    }
}

function main() {
    if (typeof wx !== 'undefined' && wx.createCanvas) {
        canvas = wx.createCanvas();
    } else {
        // 非微信环境（测试用）
        canvas = { width: 0, height: 0 };
    }
    ctx = canvas.getContext('2d');

    computeLayout();

    engine = new Match3(
        function (score, delta, combo) {},
        function (moves) {},
        function (state) {},
        function (info) {}
    );

    initAd();

    // 开启转发菜单（微信小游戏社交裂变，无需提审/认证）
    if (typeof wx !== 'undefined' && wx.updateShareMenu) {
        wx.updateShareMenu({ withShareQuotient: true });
        wx.onShareAppMessage(function () {
            return {
                title: '宝石三连 · 交换相邻宝石，三个相连就消除，一起来挑战！'
            };
        });
    }

    if (typeof wx !== 'undefined' && wx.onTouchStart) {
        wx.onTouchStart(function (e) {
            if (!e.touches || !e.touches.length) return;
            const t = e.touches[0];
            onTouch(t.clientX, t.clientY);
        });
    }

    if (typeof wx !== 'undefined' && wx.onWindowResize) {
        wx.onWindowResize(function () {
            computeLayout();
        });
    }

    const now = Date.now();
    lastTick = now;
    tick();
}

main();