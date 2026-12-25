// Copyright 2026 Synapse Malta (Liam Debono)
// SPDX-License-Identifier: Apache-2.0
// ------------------------------------------------------------------ music, made live with Web Audio
// Soft pads, a low drone, a little wind and chimes, with no sound files. Off until the person switches it on in "Just the
// globe"; the choice and the volume are kept. It plays only while the whole window is sky and the page is in front.
const AUD = { ac: null, on: false, plays: null, chord: 0, next: 0, high: 0, loop: 0, rest: 0 };
const tone = m => 440 * Math.pow(2, (m - 69) / 12), CHORDS = [[50, 57, 61, 64, 66], [47, 54, 57, 62, 64], [43, 50, 54, 59, 61], [45, 52, 59, 61, 64]], HIGH = [74, 76, 78, 81, 83, 86, 88, 90], CHIME = { rule: 62, decision: 69, task: 74, note: 78, source: 78 };
const volume = () => clamp(Number.isFinite(UI.mapVolume) ? UI.mapVolume : 60, 0, 100), loud = () => (volume() / 100) ** 2 * .9;
function audioStart() {
  if (AUD.ac) return true; const Make = window.AudioContext || window.webkitAudioContext; if (!Make) return false;
  let ac; try { ac = new Make(); } catch (e) { return false; }
  const gain = (v, to) => { const g = ac.createGain(); g.gain.value = v; if (to) g.connect(to); return g; }, wave = (f, type = 'sine') => { const o = ac.createOscillator(); o.type = type; o.frequency.value = f; o.start(); return o; };
  const press = ac.createDynamicsCompressor(); press.threshold.value = -20; press.knee.value = 12; press.ratio.value = 3; press.attack.value = .02; press.release.value = .4; press.connect(ac.destination);
  const master = gain(0, press), dry = gain(.55, master), room = ac.createConvolver(), n = Math.floor(ac.sampleRate * 5.5), echo = ac.createBuffer(2, n, ac.sampleRate);
  for (let c = 0; c < 2; c++) { const d = echo.getChannelData(c); for (let i = 0; i < n; i++) d[i] = (Math.random() * 2 - 1) * (1 - i / n) ** 2.4; } room.buffer = echo; room.connect(gain(.7, master));
  const soft = ac.createBiquadFilter(); soft.type = 'lowpass'; soft.frequency.value = 850; soft.Q.value = .4; soft.connect(dry); soft.connect(room); const pad = gain(1, soft); wave(.035).connect(gain(320, soft.frequency));
  for (const [m, v] of [[38, .05], [45, .033]]) { const g = gain(v, dry); g.connect(room); wave(.05 + Math.random() * .04).connect(gain(v * .5, g.gain)); wave(tone(m)).connect(g); }
  const hiss = ac.createBuffer(1, ac.sampleRate * 3, ac.sampleRate), h = hiss.getChannelData(0); for (let i = 0; i < h.length; i++) h[i] = Math.random() * 2 - 1;
  const wind = ac.createBufferSource(), band = ac.createBiquadFilter(); wind.buffer = hiss; wind.loop = true; band.type = 'bandpass'; band.frequency.value = 520; band.Q.value = .8; wind.connect(band); band.connect(gain(.016, room)); wave(.021).connect(gain(320, band.frequency)); wind.start();
  Object.assign(AUD, { ac, master, dry, room, pad, next: ac.currentTime + .1, high: ac.currentTime + 3 }); return true;
}
function chordAt(notes, t, long) {
  const ac = AUD.ac; notes.forEach((m, i) => { const g = ac.createGain(), top = i ? .033 : .05; g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(top, t + 5); g.gain.setValueAtTime(top, t + long); g.gain.linearRampToValueAtTime(0, t + long + 7); g.connect(AUD.pad);
    for (const c of [-6, 6]) { const o = ac.createOscillator(); o.type = i < 2 ? 'triangle' : 'sawtooth'; o.frequency.value = tone(m); o.detune.value = c + Math.random() * 4 - 2; o.connect(g); o.start(t); o.stop(t + long + 7.2); } });
}
function bell(m, top, fade, side = 0, near = .35) {
  const ac = AUD.ac; if (!ac || !AUD.plays || ac.state !== 'running') return; const t = ac.currentTime + .01, out = ac.createGain(), dry = ac.createGain(); let end = out; if (ac.createStereoPanner) { end = ac.createStereoPanner(); end.pan.value = side; out.connect(end); } dry.gain.value = near; end.connect(dry); dry.connect(AUD.dry); end.connect(AUD.room);
  for (const [r, a] of [[1, 1], [2, .32], [3.01, .12], [4.2, .05]]) { const o = ac.createOscillator(), g = ac.createGain(); o.frequency.value = tone(m) * r; g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(top * a, t + .008); g.gain.exponentialRampToValueAtTime(.0001, t + fade / (r * .7 + .3)); o.connect(g); g.connect(out); o.start(t); o.stop(t + fade + .1); }
}
function musicLoop() {
  clearTimeout(AUD.loop); const ac = AUD.ac; if (!ac || !AUD.plays) return;
  if (ac.state === 'running') { const now = ac.currentTime; if (AUD.next < now) AUD.next = now + .05; while (AUD.next < now + 1) { chordAt(CHORDS[AUD.chord++ % CHORDS.length], AUD.next, 14); AUD.next += 14; } if (now >= AUD.high) { bell(HIGH[Math.floor(Math.random() * HIGH.length)], .022, 5, Math.random() * 1.6 - .8, .15); AUD.high = now + 2.5 + Math.random() * 5.5; } }
  AUD.loop = setTimeout(musicLoop, 500);
}
// called with every picture: the music follows what is on the screen
function musicTick(shows) {
  const ac = AUD.ac, plays = AUD.on && shows && !document.hidden; if (!ac || plays === AUD.plays) return; AUD.plays = plays; clearTimeout(AUD.rest); const g = AUD.master.gain; g.cancelScheduledValues(ac.currentTime);
  if (plays) { ac.resume().catch(() => {}); g.setTargetAtTime(loud(), ac.currentTime, .6); musicLoop(); } else { g.setTargetAtTime(0, ac.currentTime, .18); AUD.rest = setTimeout(() => { if (!AUD.plays) ac.suspend().catch(() => {}); }, 1500); }
}
const chime = r => { if (!AUD.plays) return; bell(CHIME[r.kind] || 76, .11, 4, 0, .5); if (r.kind === 'rule') bell(50, .05, 5, 0, .4); }, chimeRise = () => { if (AUD.plays) [62, 66, 69, 74, 78, 81].forEach((m, i) => setTimeout(() => bell(m, .07, 3.5, (i - 2.5) * .15, .45), i * 120)); };
