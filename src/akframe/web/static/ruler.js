(function (global) {
  'use strict';

  function getThemePalette() {
    const cs = getComputedStyle(document.documentElement);
    const read = (k, fb) => cs.getPropertyValue(k).trim() || fb;
    return {
      bg: read('--bg-canvas', '#0f1116'),
      surface: read('--bg-surface', '#171a22'),
      elevated: read('--bg-elevated', '#1e232e'),
      border: read('--border', '#2a303d'),
      text: read('--text-primary', '#eef2f7'),
      textSec: read('--text-secondary', '#a1aab8'),
      textMuted: read('--text-muted', '#6e788a'),
      accent: read('--accent', '#38bdf8'),
      accentText: read('--accent-text', '#07131d'),
      warn: read('--warn', '#f59e0b'),
      deploy: read('--kind-deploy', '#38bdf8'),
      skill: read('--kind-skill', '#fbbf24'),
      retreat: read('--kind-retreat', '#f87171'),
      note: read('--kind-note', '#94a3b8'),
      isAurora: document.documentElement.getAttribute('data-theme') === 'aurora',
    };
  }

  function _auroraLinearGrad(ctx, x0, x1) {
    const g = ctx.createLinearGradient(x0, 0, x1, 0);
    g.addColorStop(0, '#2dd4bf');
    g.addColorStop(0.52, '#56b6f7');
    g.addColorStop(1, '#a78bfa');
    return g;
  }

  class PrtsRuler {
    constructor(canvas, host, onCueClick) {
      this.canvas = canvas;
      this.host = host;
      this.ctx = canvas.getContext('2d');
      this.onCueClick = onCueClick;

      this.cues = [];
      this.targetFrame = 0;
      this.smoothFrame = 0;
      this.running = false;
      this.fpsRate = 30.0;
      this.fontSize = 18;
      this.spanFrames = 150;
      this.leadFrames = 0;

      this._lastNow = performance.now();
      this._hitBoxes = [];
      this._dpr = Math.max(1, window.devicePixelRatio || 1);
      this._w = 400;
      this._h = 400;

      this._bindEvents();
      this._loop = this._loop.bind(this);
      requestAnimationFrame(this._loop);
    }

    _bindEvents() {
      const resize = () => {
        const rect = this.host.getBoundingClientRect();
        this._dpr = Math.max(1, window.devicePixelRatio || 1);
        this._w = Math.max(160, Math.floor(rect.width));
        this._h = Math.max(160, Math.floor(rect.height));
        this.canvas.width = Math.floor(this._w * this._dpr);
        this.canvas.height = Math.floor(this._h * this._dpr);
      };
      if (window.ResizeObserver) {
        new ResizeObserver(resize).observe(this.host);
      } else {
        window.addEventListener('resize', resize);
      }
      resize();

      this.canvas.addEventListener('click', (ev) => {
        if (!this.onCueClick) return;
        const rect = this.canvas.getBoundingClientRect();
        const x = ev.clientX - rect.left;
        const y = ev.clientY - rect.top;
        for (const hb of this._hitBoxes) {
          if (x >= hb.x && x <= hb.x + hb.w && y >= hb.y && y <= hb.y + hb.h) {
            this.onCueClick(hb.cue);
            break;
          }
        }
      });
    }

    setCues(cues) {
      this.cues = Array.isArray(cues) ? cues : [];
    }

    setOptions({ fontSize, spanFrames, leadFrames }) {
      if (typeof fontSize === 'number') this.fontSize = Math.max(14, Math.min(26, fontSize));
      if (typeof spanFrames === 'number') this.spanFrames = Math.max(60, Math.min(360, spanFrames));
      if (typeof leadFrames === 'number') this.leadFrames = Math.max(0, Math.min(10, leadFrames));
    }

    pushTelemetry(frameFloat, running, fpsRate) {
      const f = Number(frameFloat) || 0;
      if (!running || Math.abs(f - this.smoothFrame) > 8.0 || f < this.smoothFrame) {
        this.smoothFrame = f;
      }
      this.targetFrame = f;
      this.running = Boolean(running);
      this.fpsRate = Number(fpsRate) || 30.0;
    }

    _loop(now) {
      const dt = Math.min(0.05, Math.max(0.001, (now - this._lastNow) / 1000.0));
      this._lastNow = now;
      if (this.running) {
        const pred = this.targetFrame + this.fpsRate * dt * 0.4;
        const alpha = 1.0 - Math.exp(-dt * 26.0);
        this.smoothFrame += (pred - this.smoothFrame) * alpha;
        if (Math.abs(this.targetFrame - this.smoothFrame) < 0.02) {
          this.smoothFrame = this.targetFrame;
        }
      } else {
        this.smoothFrame = this.targetFrame;
      }
      this.render();
      requestAnimationFrame(this._loop);
    }

    render() {
      const ctx = this.ctx;
      const w = this._w;
      const h = this._h;
      const dpr = this._dpr;
      if (w <= 0 || h <= 0) return;

      const pal = getThemePalette();
      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.fillStyle = pal.bg;
      ctx.fillRect(0, 0, w, h);

      if (pal.isAurora) {
        const gLeft = ctx.createRadialGradient(w * 0.14, h * 0.16, 0, w * 0.14, h * 0.16, Math.max(w, h) * 0.65);
        gLeft.addColorStop(0, 'rgba(45, 212, 191, 0.09)');
        gLeft.addColorStop(1, 'rgba(45, 212, 191, 0)');
        ctx.fillStyle = gLeft;
        ctx.fillRect(0, 0, w, h);

        const gRight = ctx.createRadialGradient(w * 0.88, h * 0.22, 0, w * 0.88, h * 0.22, Math.max(w, h) * 0.68);
        gRight.addColorStop(0, 'rgba(139, 92, 246, 0.12)');
        gRight.addColorStop(1, 'rgba(139, 92, 246, 0)');
        ctx.fillStyle = gRight;
        ctx.fillRect(0, 0, w, h);
      }

      const rulerX = 74;
      const pxPerFrame = h / this.spanFrames;
      const pointerY = h * 0.5;
      const frame = this.smoothFrame;

      // 刻度槽区域底
      ctx.fillStyle = pal.surface;
      ctx.fillRect(0, 0, rulerX, h);
      ctx.strokeStyle = pal.border;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(rulerX + 0.5, 0);
      ctx.lineTo(rulerX + 0.5, h);
      ctx.stroke();

      // 可见帧范围
      const fMin = Math.floor(frame - (pointerY / pxPerFrame) - 10);
      const fMax = Math.ceil(frame + ((h - pointerY) / pxPerFrame) + 10);
      const firstTick = Math.max(0, Math.floor(fMin / 5) * 5);

      ctx.font = '600 12px "Bahnschrift", "Segoe UI", sans-serif';
      ctx.textBaseline = 'middle';
      ctx.textAlign = 'right';

      for (let f = firstTick; f <= fMax; f += 5) {
        const y = pointerY + (f - frame) * pxPerFrame;
        if (y < -12 || y > h + 12) continue;
        const isMajor = (f % 30 === 0);
        const isMid = (!isMajor && f % 15 === 0);
        if (isMajor) {
          ctx.strokeStyle = pal.border;
          ctx.beginPath();
          ctx.moveTo(rulerX + 1, y);
          ctx.lineTo(w, y);
          ctx.stroke();

          ctx.strokeStyle = pal.textMuted;
          ctx.beginPath();
          ctx.moveTo(rulerX - 14, y);
          ctx.lineTo(rulerX, y);
          ctx.stroke();

          ctx.fillStyle = pal.textSec;
          ctx.fillText(String(f), rulerX - 18, y);
        } else {
          const tickLen = isMid ? 9 : 5;
          ctx.strokeStyle = pal.border;
          ctx.beginPath();
          ctx.moveTo(rulerX - tickLen, y);
          ctx.lineTo(rulerX, y);
          ctx.stroke();
        }
      }

      // 反应提前量指示虚线
      if (this.leadFrames > 0) {
        const leadY = pointerY + this.leadFrames * pxPerFrame;
        ctx.save();
        ctx.setLineDash([4, 4]);
        ctx.strokeStyle = pal.accent;
        ctx.beginPath();
        ctx.moveTo(rulerX + 2, leadY);
        ctx.lineTo(w, leadY);
        ctx.stroke();
        ctx.restore();
      }

      // 计算下一个待执行轴与防重叠布局
      let nextIdx = -1;
      for (let i = 0; i < this.cues.length; i++) {
        if (this.cues[i].frame > frame - 0.01) {
          nextIdx = i;
          break;
        }
      }

      const rowH = Math.max(28, Math.round(this.fontSize * 1.72));
      const minGap = rowH + 6;
      const visible = [];
      for (let i = 0; i < this.cues.length; i++) {
        const c = this.cues[i];
        const rawY = pointerY + (c.frame - frame) * pxPerFrame;
        if (rawY < -60 || rawY > h + 60) continue;
        visible.push({ cue: c, idx: i, rawY, labelY: rawY });
      }

      // 保留指针附近至少 18px，防遮挡「现在」线
      for (const item of visible) {
        if (item.idx === nextIdx && item.labelY < pointerY + rowH * 0.56) {
          item.labelY = Math.max(item.rawY, pointerY + rowH * 0.56);
        }
      }
      for (let i = 1; i < visible.length; i++) {
        if (visible[i].labelY - visible[i - 1].labelY < minGap) {
          visible[i].labelY = visible[i - 1].labelY + minGap;
        }
      }

      this._hitBoxes = [];
      for (const item of visible) {
        const c = item.cue;
        const isPast = c.frame <= frame;
        const isNext = item.idx === nextIdx;
        const dist = c.frame - (frame + this.leadFrames);
        const isImminent = isNext && dist >= -0.2 && dist <= 3.1;
        const kindColor = pal[c.kind] || pal.accent;

        const cardX = rulerX + 8;
        const cardW = Math.max(120, w - cardX - 10);
        const cardY = item.labelY - rowH * 0.5;

        // 刻度锚点圆点与牵引折线
        ctx.fillStyle = isPast ? pal.textMuted : kindColor;
        ctx.beginPath();
        ctx.arc(rulerX, item.rawY, isNext ? 4.5 : 3, 0, Math.PI * 2);
        ctx.fill();

        if (Math.abs(item.labelY - item.rawY) > 2) {
          ctx.strokeStyle = pal.border;
          ctx.beginPath();
          ctx.moveTo(rulerX + 3, item.rawY);
          ctx.lineTo(cardX, item.labelY);
          ctx.stroke();
        }

        // 卡片底色
        if (isImminent) {
          ctx.fillStyle = pal.isAurora ? _auroraLinearGrad(ctx, cardX, cardX + cardW) : pal.accent;
          this._roundRect(ctx, cardX, cardY, cardW, rowH, 6);
          ctx.fill();
        } else if (isNext) {
          ctx.fillStyle = pal.elevated;
          this._roundRect(ctx, cardX, cardY, cardW, rowH, 6);
          ctx.fill();
          ctx.strokeStyle = pal.accent;
          ctx.lineWidth = 1.2;
          ctx.stroke();
          ctx.lineWidth = 1;
        } else if (!isPast) {
          ctx.fillStyle = pal.surface;
          this._roundRect(ctx, cardX, cardY, cardW, rowH, 5);
          ctx.fill();
        }

        // 左侧动作色条
        ctx.fillStyle = isImminent ? pal.accentText : (isPast ? pal.textMuted : kindColor);
        ctx.fillRect(cardX + 1, cardY + 3, 3, rowH - 6);

        // 右侧帧号与倒计时徽章
        let rightEdge = cardX + cardW - 10;
        const frameTxt = String(c.frame);
        ctx.font = `700 ${Math.max(13, Math.round(this.fontSize * 0.78))}px "Bahnschrift", "Segoe UI", sans-serif`;
        ctx.textAlign = 'right';
        ctx.fillStyle = isImminent ? pal.accentText : (isPast ? pal.textMuted : pal.textSec);
        ctx.fillText(frameTxt, rightEdge, item.labelY);
        const fWidth = ctx.measureText(frameTxt).width;
        rightEdge -= fWidth + 8;

        if (isNext && !isImminent) {
          const cdTxt = `-${Math.max(0, Math.ceil(c.frame - frame))}f`;
          ctx.font = '700 12px "Bahnschrift", "Segoe UI", sans-serif';
          const cdW = ctx.measureText(cdTxt).width + 12;
          const badgeX = rightEdge - cdW;
          const badgeY = item.labelY - 10;
          ctx.fillStyle = pal.accent;
          this._roundRect(ctx, badgeX, badgeY, cdW, 20, 4);
          ctx.fill();
          ctx.fillStyle = pal.accentText;
          ctx.textAlign = 'center';
          ctx.fillText(cdTxt, badgeX + cdW / 2, item.labelY);
          rightEdge = badgeX - 8;
        }

        // 左侧操作文本
        ctx.textAlign = 'left';
        const textX = cardX + 12;
        const maxTxtW = Math.max(40, rightEdge - textX);
        let cursorX = textX;
        if (c.action) {
          ctx.font = `700 ${this.fontSize}px "Microsoft YaHei UI", "Segoe UI", sans-serif`;
          ctx.fillStyle = isImminent ? pal.accentText : (isPast ? pal.textMuted : pal.text);
          const actW = ctx.measureText(c.action).width;
          ctx.fillText(c.action, cursorX, item.labelY);
          cursorX += actW + 8;
        }
        const bodyTxt = c.body || (!c.action ? c.text : '');
        if (bodyTxt) {
          ctx.font = `500 ${Math.max(13, Math.round(this.fontSize * 0.88))}px "Microsoft YaHei UI", "Segoe UI", sans-serif`;
          ctx.fillStyle = isImminent ? pal.accentText : (isPast ? pal.textMuted : pal.textSec);
          const avail = Math.max(20, maxTxtW - (cursorX - textX));
          ctx.fillText(this._clipText(ctx, bodyTxt, avail), cursorX, item.labelY);
        }

        this._hitBoxes.push({ x: cardX, y: cardY, w: cardW, h: rowH, cue: c });
      }

      // 上下边缘柔和暗角渐隐
      const topGrad = ctx.createLinearGradient(0, 0, 0, 26);
      topGrad.addColorStop(0, pal.bg);
      topGrad.addColorStop(1, 'rgba(0,0,0,0)');
      ctx.fillStyle = topGrad;
      ctx.fillRect(0, 0, w, 26);

      const botGrad = ctx.createLinearGradient(0, h - 26, 0, h);
      botGrad.addColorStop(0, 'rgba(0,0,0,0)');
      botGrad.addColorStop(1, pal.bg);
      ctx.fillStyle = botGrad;
      ctx.fillRect(0, h - 26, w, 26);

      // 「现在」准星线与胶囊徽标（压在最上层）
      ctx.strokeStyle = pal.accent;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(rulerX - 18, pointerY);
      ctx.lineTo(w, pointerY);
      ctx.stroke();
      ctx.lineWidth = 1;

      const nowStr = `现在 ${frame.toFixed(1)}f`;
      ctx.font = '700 12px "Bahnschrift", "Microsoft YaHei UI", sans-serif';
      const nowW = ctx.measureText(nowStr).width + 18;
      const nowX = w - nowW - 14;
      const nowY = pointerY - 11;
      ctx.fillStyle = pal.isAurora ? _auroraLinearGrad(ctx, nowX, nowX + nowW) : pal.accent;
      this._roundRect(ctx, nowX, nowY, nowW, 22, 11);
      ctx.fill();
      ctx.strokeStyle = pal.bg;
      ctx.lineWidth = 1.5;
      ctx.stroke();
      ctx.lineWidth = 1;
      ctx.fillStyle = pal.accentText;
      ctx.textAlign = 'center';
      ctx.fillText(nowStr, nowX + nowW / 2, pointerY);

      ctx.restore();
    }

    _clipText(ctx, text, maxW) {
      const clean = String(text || '').replace(/\n/g, ' / ');
      if (ctx.measureText(clean).width <= maxW) return clean;
      let s = clean;
      while (s.length > 1 && ctx.measureText(s + '…').width > maxW) {
        s = s.slice(0, -1);
      }
      return s + '…';
    }

    _roundRect(ctx, x, y, w, h, r) {
      const rad = Math.min(r, w / 2, h / 2);
      ctx.beginPath();
      ctx.moveTo(x + rad, y);
      ctx.arcTo(x + w, y, x + w, y + h, rad);
      ctx.arcTo(x + w, y + h, x, y + h, rad);
      ctx.arcTo(x, y + h, x, y, rad);
      ctx.arcTo(x, y, x + w, y, rad);
      ctx.closePath();
    }
  }

  global.PrtsRuler = PrtsRuler;
})(window);
