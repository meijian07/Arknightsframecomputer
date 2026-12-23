(function (global) {
  'use strict';

  class PrtsAudio {
    constructor() {
      this.ctx = null;
      this.enabled = false;
      this.profile = 'pulse';
      this.volume = 0.45;
      this._fired = new Set();
      this._lastFrame = -1;
    }

    configure({ enabled, profile, volume }) {
      if (typeof enabled === 'boolean') this.enabled = enabled;
      if (profile) this.profile = profile;
      if (typeof volume === 'number') this.volume = Math.max(0, Math.min(1, volume));
    }

    reset() {
      this._fired.clear();
      this._lastFrame = -1;
    }

    _ensureCtx(force = false) {
      if (!force && (!this.enabled || this.profile === 'mute')) return null;
      if (!this.ctx) {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) return null;
        this.ctx = new AC();
      }
      if (this.ctx.state === 'suspended') {
        this.ctx.resume().catch(() => {});
      }
      return this.ctx;
    }

    beep(freq, durSec, gainScale = 1.0, wave = 'sine', { force = false, volumeOverride = null } = {}) {
      const ctx = this._ensureCtx(force);
      const vol = volumeOverride !== null ? Math.max(0, Math.min(1, Number(volumeOverride))) : this.volume;
      if (!ctx || vol <= 0.005) return;
      const now = ctx.currentTime;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = wave;
      osc.frequency.setValueAtTime(freq, now);
      const peak = Math.max(0.01, vol * 0.24 * gainScale);
      gain.gain.setValueAtTime(0.0001, now);
      gain.gain.exponentialRampToValueAtTime(peak, now + 0.008);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + durSec);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now);
      osc.stop(now + durSec + 0.015);
    }

    preview({ profile, volume } = {}) {
      const prof = profile || this.profile || 'pulse';
      const vol = typeof volume === 'number' ? Math.max(0, Math.min(1, volume)) : this.volume;
      if (vol <= 0.005) return false;
      const isTactical = prof === 'tactical';
      const wave = isTactical ? 'triangle' : 'sine';
      const seq = [
        { f: isTactical ? 710 : 580, d: 0.055, g: 0.55 },
        { f: isTactical ? 800 : 640, d: 0.055, g: 0.65 },
        { f: isTactical ? 890 : 700, d: 0.055, g: 0.75 },
        { f: isTactical ? 1120 : 880, d: 0.11, g: 1.1 },
      ];
      seq.forEach((step, idx) => {
        setTimeout(() => this.beep(step.f, step.d, step.g, wave, { force: true, volumeOverride: vol }), idx * 220);
      });
      return true;
    }

    evaluate(frameFloat, cues, leadFrames = 0) {
      if (!cues || !cues.length) return;
      if (frameFloat < this._lastFrame - 2.0) {
        this.reset();
      }
      this._lastFrame = frameFloat;
      if (!this.enabled || this.profile === 'mute') return;

      const lead = Math.max(0, Number(leadFrames) || 0);
      const isTactical = this.profile === 'tactical';
      const wave = isTactical ? 'triangle' : 'sine';

      for (const cue of cues) {
        const target = Number(cue.frame) - lead;
        const diff = target - frameFloat;
        if (diff <= 0 && diff > -1.8) {
          const k = `hit:${cue.id}:${cue.frame}`;
          if (!this._fired.has(k)) {
            this._fired.add(k);
            this.beep(isTactical ? 1120 : 880, 0.095, 1.1, wave);
          }
        } else if (diff > 0 && diff <= 3.1) {
          const step = Math.ceil(diff);
          if (step >= 1 && step <= 3) {
            const k = `pre:${cue.id}:${step}`;
            if (!this._fired.has(k)) {
              this._fired.add(k);
              const f = isTactical ? (620 + (4 - step) * 90) : (520 + (4 - step) * 60);
              this.beep(f, 0.055, 0.55, wave);
            }
          }
        }
      }
    }
  }

  global.PrtsAudio = new PrtsAudio();
})(window);
