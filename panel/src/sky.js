// Copyright 2026 Synapse Malta (Liam Debono)
// SPDX-License-Identifier: Apache-2.0
// ------------------------------------------------------------------ the sky: every project is a globe (WebGL 2)
// A globe is what it was in 8.0: each memory a star on its surface, topics as continents, the memory engine as the sun
// in the middle, the AI apps on their orbits with their checkpoints behind them. One sky draws them all: on the Memory map,
// beside the page of a project, and as the face of each project on every other page.
const TAU = Math.PI * 2, GOLDEN = Math.PI * (3 - Math.sqrt(5)), DP = 4.6, RM = matchMedia('(prefers-reduced-motion: reduce)').matches;
const clamp = (x, a = 0, b = 1) => x < a ? a : x > b ? b : x, lerp = (a, b, t) => a + (b - a) * t;
const norm = v => { const l = Math.hypot(...v) || 1; return v.map(x => x / l); };
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const ease = t => t < .5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
const BLUE = [.357, .608, .91], SOFT = [.72, .8, .92], ORANGE = [.95, .65, .353], PALE = [.63, .73, .89], WHITE = [.91, .93, .96];
// size at a radius of 215, colour, drawing: 0 dot, 1 dot with glow, 2 ring, 3 dot in a ring, 4 waits for an OK, 5 dust, 6 checkpoint
// each project has its own night: from blue to violet, never a colour that means something. Its card, its small face and its page share it
const HUES = [218, 236, 200, 250, 210, 190, 262, 226, 243, 205];
const lookOf = r => r.state === 'waiting' ? [6.4, BLUE, 4] : r.kind === 'decision' ? [6, BLUE, 1] : r.kind === 'rule' ? [5.4, BLUE, 3]
  : r.kind === 'task' ? (r.state === 'done' ? [2.6, SOFT.map(c => c * .8), 0] : [4.7, ORANGE, 2]) : r.kind === 'source' ? [3.6, PALE, 2] : [3, SOFT, 0];
const RINGS = { claude: { tilt: -14, roll: -24, rf: 1.42 }, codex: { tilt: -14, roll: 24, rf: 1.34 } }, RING_OF = { code: 'claude', cowork: 'claude', codex: 'codex', openclaw: 'codex' }, RIDE = { code: .1, cowork: 2.05, codex: .7, openclaw: 3.7 };
function ringPoint(name, t) {
  const R = RINGS[name], a = R.tilt * Math.PI / 180, c = R.roll * Math.PI / 180, x = Math.cos(t), z = Math.sin(t), y = -z * Math.sin(a), w = z * Math.cos(a);
  return [(x * Math.cos(c) - y * Math.sin(c)) * R.rf, -(x * Math.sin(c) + y * Math.cos(c)) * R.rf, w * R.rf];
}

const VS_HEAD = `#version 300 es
precision highp float; uniform vec2 uRes, uC; uniform float uR; uniform mat3 uM;
vec2 at(vec3 q){ float s=${DP.toFixed(1)}/(${DP.toFixed(1)}-q.z); return uC+q.xy*uR*s; }
vec4 clip(vec2 p){ return vec4(p/uRes*2.-1.,0.,1.); }`;
// A glow is light without a body: colour, but nothing that covers. Safari leaves out a place where nothing covers, glow and
// all, and shows the edge in small blocks; so a glow covers a two hundredth, which no eye sees.
const LIT = 'vec4 lit_(vec3 c,float a){ return vec4(c,max(a,step(.003,max(c.r,max(c.g,c.b)))*.005)); }';
const SHADERS = {
  body: [VS_HEAD + `
layout(location=0) in vec2 aQ; void main(){ gl_Position=clip(uC+aQ*uR*1.9); }`, `#version 300 es
precision highp float; uniform vec2 uC; uniform float uR, uA, uPart, uWake, uRise; uniform mat3 uM; out vec4 o;
const float PI=3.14159265; float line(float v,float w){ return 1.-smoothstep(0.,w,abs(v)); } ${LIT}
void main(){
  vec2 p=(gl_FragCoord.xy-uC)/uR; float d=length(p);
  if(uPart>.5){                                        // the sun in the middle: the memory engine
    d/=uRise; float px=1./(uR*uRise), disc=1.-smoothstep(.15-px,.15+px,d), ring=1.-smoothstep(max(.0035,px*.55),max(.0035,px*.55)+px*1.5,abs(d-.2));
    vec3 c=mix(vec3(1.,.985,.945),vec3(1.,.875,.62),smoothstep(.055,.152,d)*.8)*disc+vec3(1.,.84,.48)*(ring*.8+exp(-d*d*7.)*(.34+.12*uWake)*(1.-disc)+exp(-d*d*30.)*.5*(1.-disc));
    o=lit_(c*uA,disc*uA); return; }
  float e=1.3/uR, lit=.5+.5*dot(p/max(d,.001),normalize(vec2(-.55,.72))), in_=1.-smoothstep(1.-e,1.+e,d);
  vec3 air=vec3(.24,.42,.8)*exp(-max(d-1.,0.)*8.)*smoothstep(1.85,1.,d)*(.2+.34*lit), c=vec3(0.);
  if(d<1.+e){
    float z=sqrt(max(0.,1.-d*d)); vec3 n=vec3(p,z); float sun=clamp(dot(n,normalize(vec3(-.5,.62,.6))),0.,1.);
    c=mix(vec3(.05,.082,.17),vec3(.098,.168,.32),smoothstep(0.,.75,sun)); c=mix(c,vec3(.165,.268,.48),pow(sun,3.)*.65);
    c+=vec3(.2,.37,.74)*pow(1.-z,3.2)*(.18+.75*lit);
    vec3 q=transpose(uM)*n; float lat=asin(clamp(q.y,-1.,1.)), lon=atan(q.x,q.z), w=1.15/(uR*max(z,.1)), cl=cos(lat);
    float g=max(line((fract(lat/(PI/6.)+.5)-.5)*(PI/6.),w), line((fract(lon/(PI/6.)+.5)-.5)*(PI/6.)*cl,w)*smoothstep(.02,.2,cl));
    c+=vec3(.45,.6,.92)*g*.1*smoothstep(0.,.4,z)+vec3(.5,.36,.16)*exp(-d*d*2.6)*.2;
  }
  o=lit_((c*in_+air*(1.-in_))*uA,in_*uA*.95);
}`],
  dots: [VS_HEAD + `
layout(location=0) in vec3 aP; layout(location=1) in vec3 aC; layout(location=2) in vec2 aK; layout(location=3) in vec3 aD;
uniform float uSide,uA,uPS,uDpr,uT,uIn,uClear; out vec3 vC; out float vA,vR,vS,vHi; flat out float vK;
void main(){ vec3 q=uM*aP; gl_PointSize=1.; gl_Position=vec4(2.,2.,2.,1.); vA=0.;vR=0.;vS=1.;vC=aC;vK=aK.x;vHi=aD.y;
  if(aD.x<.004||(uSide>0.?q.z<0.:q.z>=0.)) return;
  float s=${DP.toFixed(1)}/(${DP.toFixed(1)}-q.z), big=1.+aD.y*.32, r=aK.y*uPS*s*big*(.35+.65*min(1.,aD.x))*uDpr;
  gl_Position=clip(at(q)); float halo=aK.x>6.5?6.:(aK.x==1.||aK.x==4.||aD.y>.02)?7.:2.; vR=r; vS=r*halo+4.*uDpr; gl_PointSize=vS;
  float depth=uSide>0.?mix(.5,.85,uIn)+mix(.5,.15,uIn)*smoothstep(0.,.5,q.z):mix(.2,.62,uIn); vA=min(1.,aD.x)*uA*depth*(1.-.86*aD.z)*(1.-uClear*(1.-smoothstep(.3,.86,length(q.xy)))*(1.-min(1.,aD.y))); }`, `#version 300 es
precision highp float; in vec3 vC; in float vA,vR,vS,vHi; flat in float vK; uniform float uT,uDpr; out vec4 o;
float dot_(float d,float r){ return 1.-smoothstep(r-.7,r+.7,d); } ${LIT}
void main(){ if(vA<=0.) discard; vec2 v=(gl_PointCoord-.5)*vS; float d=length(v), w=max(1.1*uDpr,vR*.3), a=0.,g=0.; vec3 c=vC;
  if(vK>6.5){ a=dot_(d,vR); g=.2*dot_(d,vR*1.9)+exp(-d*d/(vR*vR*5.))*.35; }
  else if(vK<.5||vK>4.5&&vK<5.5){ a=dot_(d,vR); if(vK>4.5) a*=.55; }
  else if(vK<1.5){ a=dot_(d,vR); vec2 q=abs(v); g=exp(-d*d/(vR*vR*4.))*.55+.5*exp(-min(q.x,q.y)*2.2/uDpr)*exp(-d/(vR*1.15)); }
  else if(vK<2.5){ a=dot_(d,vR)*smoothstep(vR-w-.6,vR-w+.6,d); }
  else if(vK<3.5){ a=max(dot_(d,vR*.56),dot_(d,vR)*smoothstep(vR-w*.7-.6,vR-w*.7+.6,d)); }
  else if(vK<4.5){ float R=vR*(1.75+.12*sin(uT*2.6)); a=dot_(d,vR*.8); float k=dot_(d,R)*smoothstep(R-w-.6,R-w+.6,d); c=mix(c,vec3(1.,.83,.38),k); a=max(a,k); g=exp(-d*d/(vR*vR*4.))*.35; }
  else { float m=abs(v.x)+abs(v.y); a=1.-smoothstep(vR-.7,vR+.7,m); }
  g+=vHi*exp(-d*d/(vR*vR*3.4))*.6; g*=1.-smoothstep(vS*.3,vS*.49,d); c=mix(c,vec3(1.,.985,.95),clamp(vHi*.6,0.,.92)*a);
  o=lit_((c*a+vC*g*(1.-a))*vA,a*vA); }`],
  lines: [VS_HEAD + `
layout(location=0) in vec2 aQ; layout(location=1) in vec3 aA; layout(location=2) in vec3 aB; layout(location=3) in float aW;
uniform float uSide,uW,uTurn; out float vX,vZ,vL; out vec2 vP;
void main(){ vec3 a=uTurn>.5?uM*aA:aA, b=uTurn>.5?uM*aB:aB; vec2 p=at(a), q=at(b), t=q-p; float l=max(length(t),.001); vec2 n=vec2(-t.y,t.x)/l;
  float h=uW*.5+1.; vX=aQ.x*h; vZ=mix(a.z,b.z,aQ.y); vL=aW; vP=mix(p,q,aQ.y); gl_Position=clip(vP+n*vX+t/l*(aQ.y*2.-1.)*.4); }`, `#version 300 es
precision highp float; in float vX,vZ,vL; in vec2 vP; uniform vec3 uCol; uniform float uA,uW,uR,uTurn,uSide,uE,uClear; uniform vec2 uC; out vec4 o;
void main(){ float a=(1.-smoothstep(uW*.5-.6,uW*.5+.6,abs(vX)))*uA*vL;
  if(uTurn>.5){ if(uSide>0.?vZ<0.:vZ>=0.) discard; a*=(uSide>0.?(.2+.8*smoothstep(0.,.6,vZ)):.28)*(1.-uClear*(1.-smoothstep(.3,.86,distance(vP,uC)/uE))); }
  else { if(uSide>0.?vZ<0.:vZ>=0.) discard; if(vZ<0.) a*=.34+.5*smoothstep(uE*.985,uE*1.02,distance(vP,uC)); }
  o=vec4(uCol*a,0.+a*.4); }`],
  stars: [`#version 300 es
precision highp float; layout(location=0) in vec4 aS; uniform vec2 uRes; uniform vec3 uCam; uniform float uT,uDpr; out float vA;
void main(){ float z=.25+aS.z*.75; vec2 p=fract(aS.xy+uCam.xy*z*.12)-.5; p*=1.+uCam.z*z*.16; gl_Position=vec4(p*2.1,0.,1.);
  gl_PointSize=(.7+aS.z*aS.z*1.7)*uDpr+1.; vA=(.16+.6*aS.z)*(.75+.25*sin(uT*(.4+aS.w)+aS.w*40.)); }`, `#version 300 es
precision highp float; in float vA; out vec4 o; void main(){ float d=length(gl_PointCoord-.5)*2.; float a=(1.-smoothstep(.2,1.,d))*vA; o=vec4(vec3(.84,.9,1.)*a,a*.3); }`],
};

// the dotted line of a family: from the edge of one globe to the edge of the other, bent a little
const kinLine = (p, c) => { const dx = c.x - p.x, dy = c.y - p.y, d = Math.hypot(dx, dy) || 1, a = (p.R * 1.03 + 2) / d, b = 1 - (c.R * 1.03 + 2) / d; return b > a ? [p.x + dx * a, p.y + dy * a, p.x + dx / 2 - dy * .1, p.y + dy / 2 + dx * .1, p.x + dx * b, p.y + dy * b] : null; };

class Globe {
  constructor(P) {
    const r = rng(hash(P.id + 'g')); this.P = P; this.id = P.id;
    this.yaw = r() * TAU; this.cut = null; this.pitch = .3; this.vy = 0; this.vp = 0; this.goal = null;
    this.x = this.y = 0; this.R = this.base = 10; this.by = 0; this.drop = 0; this.scale = 1; this.a = 0; this.from = null; this.to = null; this.t = 1;
    this.build();
  }
  // everything on the globe, worked out from the project's memories, again whenever they were read anew. Topics are
  // continents: spread evenly, the largest first; each memory has its place on its continent. A star that was there keeps
  // its light, a new one comes up.
  build() {
    const P = this.P, r = rng(hash(P.id + 'b')), was = this.byRec || new Map(), shown = P.records.filter(x => x.state !== 'old');
    const size = {}; for (const x of shown) size[x.topic] = (size[x.topic] || 0) + 1;
    const names = P.topics.slice().sort((a, b) => size[b] - size[a]), k = Math.max(1, names.length), tilt = r() * TAU;
    this.topics = names.map((name, i) => {
      const y = 1 - (i + .5) / k * 2, s = Math.sqrt(1 - y * y), th = GOLDEN * i + tilt;
      return { name, c: norm([Math.cos(th) * s, y * .86, Math.sin(th) * s]), list: shown.filter(x => x.topic === name) };
    });
    this.nodes = [];
    const rank = { decision: 0, rule: 1, note: 2, task: 3, source: 4 };
    for (const tp of this.topics) {
      const m = tp.list.length, wide = Math.min(1.5, .16 + .054 * Math.sqrt(m));
      tp.list.slice().sort((a, b) => rank[a.kind] - rank[b.kind] || a.at - b.at)
        .forEach((rec, i) => this.nodes.push({ rec, tp, p: this.cap(tp.c, wide * Math.sqrt((i + .35) / (m + .35)), i * GOLDEN + r() * .7), at: rec.at, on: was.has(rec.id) ? was.get(rec.id).on : 0, hi: 0, dim: 0 }));
      for (let i = 0; i < Math.min(90, Math.round(m * .7)); i++)
        this.nodes.push({ rec: null, tp, p: this.cap(tp.c, wide * 1.55 * Math.sqrt(r()), r() * TAU), at: tp.list[i % m].at, on: 0, hi: 0, dim: 0 });
    }
    this.relax(); this.byRec = new Map(); this.grid = null;
    this.nodes.forEach((n, i) => { n.i = i; n.wait = r() * .85; if (n.rec) this.byRec.set(n.rec.id, n); });
    for (const tp of this.topics) { const s = [0, 0, 0]; for (const n of this.nodes) if (n.tp === tp && n.rec) for (let j = 0; j < 3; j++) s[j] += n.p[j]; tp.c = norm(s); }
    // the constellations: each star joined to its two nearest neighbours of the same topic
    this.lines = []; const seen = new Set();
    for (const tp of this.topics) {
      const g = this.nodes.filter(n => n.tp === tp);
      for (const a of g) {
        let one = null, two = null, d1 = 9, d2 = 9;
        for (const b of g) { if (b === a) continue; const x = a.p[0] - b.p[0], y = a.p[1] - b.p[1], z = a.p[2] - b.p[2], d = x * x + y * y + z * z; if (d < d1) { two = one; d2 = d1; one = b; d1 = d; } else if (d < d2) { two = b; d2 = d; } }
        for (const b of [one, two]) if (b) { const key = Math.min(a.i, b.i) * 1e6 + Math.max(a.i, b.i); if (!seen.has(key)) { seen.add(key); this.lines.push([a, b]); } }
      }
    }
    this.arcs = [];
    for (const app of P.apps) {
      const own = shown.filter(x => x.app === app && x.state !== 'deleted').sort((a, b) => a.at - b.at).map(x => this.byRec.get(x.id));
      for (let i = 1; i < own.length; i++) if (own[i].at - own[i - 1].at < .5 * DAY && r() < .4) { const a = own[i - 1].p, b = own[i].p, d = clamp(a[0] * b[0] + a[1] * b[1] + a[2] * b[2], -1, 1), th = Math.acos(d); if (th < .02 || th > 2.4) continue; let last = a; for (let k = 1; k <= 18; k++) { const t = k / 18, u = Math.sin((1 - t) * th) / Math.sin(th), v = Math.sin(t * th) / Math.sin(th), h = 1 + .07 * th * Math.sin(Math.PI * t), q = [0, 1, 2].map(j => (a[j] * u + b[j] * v) * h); this.arcs.push(...last, ...q, .25 + .75 * t); last = q; } }
    }
    this.weight = Math.pow(Math.max(14, total(P)), .3); this.dirty = true; this.stale = true; this.stamp = (this.stamp || 0) + 1;
  }
  grown(T) { const all = alive(this.P); let k = 0; for (const r of all) if (r.at <= T) k++; return k ? .3 + .7 * Math.pow(k / all.length, .5) : .0001; }
  cap(c, th, ph) {
    const u = norm(cross(Math.abs(c[1]) < .9 ? [0, 1, 0] : [1, 0, 0], c)), v = cross(c, u), s = Math.sin(th), k = Math.cos(th);
    return norm([0, 1, 2].map(j => c[j] * k + (u[j] * Math.cos(ph) + v[j] * Math.sin(ph)) * s));
  }
  // no two stars on top of each other: near ones push each other away, round after round. Only stars in neighbouring
  // boxes are looked at, so thousands of memories take as long as hundreds did.
  relax() {
    const N = this.nodes, d0 = 2.05 / Math.sqrt(N.length + 24), cell = v => Math.floor((v + 1.001) / d0), W = 4096;
    for (let k = 0; k < (N.length > 1500 ? 10 : N.length > 400 ? 14 : 22); k++) {
      const boxes = new Map(); N.forEach((n, i) => { const key = (cell(n.p[0]) * W + cell(n.p[1])) * W + cell(n.p[2]), box = boxes.get(key); if (box) box.push(i); else boxes.set(key, [i]); });
      for (let i = 0; i < N.length; i++) {
        const A = N[i], cx = cell(A.p[0]), cy = cell(A.p[1]), cz = cell(A.p[2]);
        for (let x = cx - 1; x <= cx + 1; x++) for (let y = cy - 1; y <= cy + 1; y++) for (let z = cz - 1; z <= cz + 1; z++) {
          const box = boxes.get((x * W + y) * W + z); if (!box) continue;
          for (const j of box) {
            if (j <= i) continue; const B = N[j], dx = A.p[0] - B.p[0], dy = A.p[1] - B.p[1], dz = A.p[2] - B.p[2], d = Math.hypot(dx, dy, dz);
            if (d >= d0 || d === 0) continue; const f = (d0 - d) / d * .5, a = f * (A.rec ? .35 : 1), b = f * (B.rec ? .35 : 1);
            A.p = [A.p[0] + dx * a, A.p[1] + dy * a, A.p[2] + dz * a]; B.p = [B.p[0] - dx * b, B.p[1] - dy * b, B.p[2] - dz * b];
          }
        }
      }
      for (const n of N) n.p = norm(n.p);
    }
  }
  turned(p) {
    const c = Math.cos(this.yaw), s = Math.sin(this.yaw), k = Math.cos(this.pitch), m = Math.sin(this.pitch), x = p[0] * c + p[2] * s, z = -p[0] * s + p[2] * c;
    return [x, p[1] * k - z * m, p[1] * m + z * k];
  }
  screen(p, still) { const q = still ? p : this.turned(p), s = DP / (DP - q[2]); return { x: this.x + q[0] * this.R * s, y: this.y - q[1] * this.R * s, z: q[2] }; }
  // where a memory is now: on the glass, or, as a rule while the globe is looked into, close to the sun. Above zero: in sight
  at(n) { const m = this.cut && this.cut.where.get(n); return !m ? this.screen(n.p) : { x: m.x, y: m.y, z: 1 }; }
  matrix() { const c = Math.cos(this.yaw), s = Math.sin(this.yaw), k = Math.cos(this.pitch), m = Math.sin(this.pitch); return [c, s * m, -s * k, 0, k, m, s, -c * m, c * k]; }
  // turn so that a place on the globe faces the reader, a little to the right where the page begins
  faceTo(p, tx = .34, ty = .08) {
    const ro = Math.hypot(p[0], p[2]) || .001, al = Math.atan2(p[0], p[2]), an = Math.asin(clamp(tx / ro, -.85, .85)), z = ro * Math.cos(an), h = Math.hypot(p[1], z) || .001;
    let yaw = an - al; while (yaw - this.yaw > Math.PI) yaw -= TAU; while (yaw - this.yaw < -Math.PI) yaw += TAU;
    this.goal = { yaw, pitch: clamp(Math.atan2(p[1], z) - Math.asin(clamp(ty / h, -1, 1)), -1.15, 1.15) }; this.vy = this.vp = 0;
  }
}

class Sky {
  constructor(canvas) {
    this.canvas = canvas; this.T = null; this.time = 0; this.cam = [0, 0, 0]; this.camTo = [0, 0, 0]; this.born = performance.now(); this.onFrame = () => {}; this.pan = 0; this.zoom = 1; this.web = 'web'; this.globes = []; this.cells = []; this.offstage = false;
    this.gl = canvas.getContext('webgl2', { alpha: true, premultipliedAlpha: true, antialias: true, powerPreference: 'low-power' }); this.flat = this.gl ? null : canvas.getContext('2d');
    if (this.gl) {
      this.tools();                                   // the browser may take the drawing tools away (sleep, a busy graphics chip)
      canvas.addEventListener('webglcontextlost', e => { e.preventDefault(); this.lost = true; });
      canvas.addEventListener('webglcontextrestored', () => { this.lost = false; this.tools(); for (const g of this.globes) { g.own = null; this.upload(g); g.dirty = true; } });
    }
    // full speed while something moves; a sky that only turns slowly needs no more than thirty pictures a second
    const loop = now => { requestAnimationFrame(loop); if (document.hidden || this.lost || this.calm && now - this.last < 30) return; this.frame(now); }; requestAnimationFrame(loop);
  }
  get(id) { return this.globes.find(g => g.id === id); }
  take(projects) { this.globes = projects.map(P => new Globe(P)); if (this.gl) for (const g of this.globes) this.upload(g); this.born = performance.now(); this.homeKey = null; }
  tools() {
    const gl = this.gl; this.prog = {};
    for (const [name, [vs, fs]] of Object.entries(SHADERS)) {
      const p = gl.createProgram();
      for (const [type, src] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) { const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s); if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) console.error(name, gl.getShaderInfoLog(s)); gl.attachShader(p, s); }
      gl.linkProgram(p); if (!gl.getProgramParameter(p, gl.LINK_STATUS)) console.error(name, gl.getProgramInfoLog(p));
      const u = {}; for (let i = 0; i < gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS); i++) { const n = gl.getActiveUniform(p, i).name; u[n] = gl.getUniformLocation(p, n); } this.prog[name] = { p, u };
    }
    this.quad = this.buffer(new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1])); this.strip = this.buffer(new Float32Array([-1, 0, 1, 0, -1, 1, 1, 1]));
    this.quadVAO = this.vao([[this.quad, 0, 2, 0, 0, 0]]);
    const r = rng(7), S = new Float32Array(520 * 4); for (let i = 0; i < S.length; i += 4) { S[i] = r(); S[i + 1] = r(); S[i + 2] = Math.pow(r(), 3); S[i + 3] = r(); }
    this.starVAO = this.vao([[this.buffer(S), 0, 4, 0, 0, 0]]);
    this.ringVAO = {};
    for (const name in RINGS) { const d = []; for (let i = 0; i < 180; i++) d.push(...ringPoint(name, TAU * i / 180), ...ringPoint(name, TAU * (i + 1) / 180), 1); this.ringVAO[name] = this.segments(new Float32Array(d)); }
  }
  buffer(data, usage) { const gl = this.gl, b = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b); gl.bufferData(gl.ARRAY_BUFFER, data, usage || gl.STATIC_DRAW); if (this.keep) this.keep.b.push(b); return b; }
  vao(list) { const gl = this.gl, v = gl.createVertexArray(); gl.bindVertexArray(v); for (const [b, loc, size, stride, off, div] of list) { gl.bindBuffer(gl.ARRAY_BUFFER, b); gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, size, gl.FLOAT, false, stride, off); if (div) gl.vertexAttribDivisor(loc, div); } gl.bindVertexArray(null); if (this.keep) this.keep.v.push(v); return v; }
  segments(data, live) { const b = this.buffer(data); if (live) return { n: live.length, v: this.vao([[this.strip, 0, 2, 0, 0, 0], [b, 1, 3, 24, 0, 1], [b, 2, 3, 24, 12, 1], [live.buf = this.buffer(live, this.gl.DYNAMIC_DRAW), 3, 1, 4, 0, 1]]) }; return { v: this.vao([[this.strip, 0, 2, 0, 0, 0], [b, 1, 3, 28, 0, 1], [b, 2, 3, 28, 12, 1], [b, 3, 1, 28, 24, 1]]), n: data.length / 7 }; }
  fixed(g) { const d = new Float32Array(g.nodes.length * 8); g.nodes.forEach((n, i) => { const [s, c, k] = n.rec ? lookOf(n.rec) : [1.5, SOFT, 5]; d.set([...n.p, ...c, k, s], i * 8); }); return d; }
  upload(g) {
    if (g.own) { for (const b of g.own.b) this.gl.deleteBuffer(b); for (const v of g.own.v) this.gl.deleteVertexArray(v); } g.own = this.keep = { b: [], v: [] }; if (g.cut) g.cut.buf = null;
    g.stale = true; g.fixed = this.buffer(this.fixed(g)); g.live = new Float32Array(g.nodes.length * 3); g.liveBuf = this.buffer(g.live, this.gl.DYNAMIC_DRAW);
    g.dots = this.vao([[g.fixed, 0, 3, 32, 0, 0], [g.fixed, 1, 3, 32, 12, 0], [g.fixed, 2, 2, 32, 24, 0], [g.liveBuf, 3, 3, 12, 0, 0]]);
    g.web = new Float32Array(g.lines.length); g.mesh = this.segments(new Float32Array(g.lines.flatMap(([a, b]) => [...a.p, ...b.p])), g.web);
    g.trails = this.segments(new Float32Array(g.arcs));
    const n = g.riders = g.P.apps.length * 23; g.ride = new Float32Array(n * 11); g.rideBuf = this.buffer(g.ride, this.gl.DYNAMIC_DRAW);
    g.rideVAO = this.vao([[g.rideBuf, 0, 3, 44, 0, 0], [g.rideBuf, 1, 3, 44, 12, 0], [g.rideBuf, 2, 2, 44, 24, 0], [g.rideBuf, 3, 3, 44, 32, 0]]); this.keep = null;
  }
  // the project was read anew: new stars take their places, and the sky is only laid out again when a globe's size changed
  refresh(g) { const was = g.weight; g.build(); if (g.cut) g.cut.fill(); if (Math.abs(g.weight / was - 1) > .02) this.homeKey = null; if (this.gl) this.upload(g); }
  // a memory changed its kind or state: its star is drawn anew
  redraw(g) { g.dirty = true; if (g.cut) g.cut.fill(); if (!this.gl) return; const gl = this.gl; gl.bindBuffer(gl.ARRAY_BUFFER, g.fixed); gl.bufferSubData(gl.ARRAY_BUFFER, 0, this.fixed(g)); g.dirty = true; }

  // ---------------------------------------------------------------- where the globes stand
  // spread over a piece of the screen: bigger memories get bigger globes, no globe runs over a name, a child stays near
  // its parent. It tries several beginnings, largest globes first, and keeps the one that leaves the smallest empty
  // patches; the same projects always get the same sky. When they do not fit, the home sky grows taller and scrolls.
  arrange(view, away, grow) {
    let stage = view, worst = null; const family = this.ordered();
    const G = this.globes.slice().sort((a, b) => b.weight - a.weight), tight = innerWidth < 900, sum = G.reduce((s, g) => s + g.weight * g.weight, 0), area = stage.w * stage.h - (away ? away.w * away.h * .7 : 0), pad = tight ? 4 : 8;
    const waits = g => g.P.records.some(r => r.state === 'waiting') || !g.P.ready && (g.P.card.waiting || []).length > 0, why = g => Math.ceil((g.P.whyNot || '').length / 31), said = g => why(g) && Math.min(97, g.P.whyNot.length * 3.1 / why(g) + 14), half = g => Math.max(said(g), tight ? Math.max(g.P.name.length * 4.3 + 10 + (waits(g) ? 14 : 0), 52) : Math.max(g.P.name.length * 4.9 + 12, waits(g) ? 76 : 56)), foot = g => (tight ? (stage.h < 420 ? 26 : 46) : 55 + (waits(g) ? 29 : 0)) + why(g) * 19, grid = [];      // why a project can only be read stands under its name, in one or two lines
    for (let x = stage.x + 30; x < stage.x + stage.w; x += 60) for (let y = stage.y + 30; y < stage.y + stage.h; y += 60) if (!away || (x > away.x + away.w || y > away.y + away.h) && !(away.far && x > away.far.x && y < away.far.y)) grid.push([x, y]);
    const holes = B => grid.reduce((s, [x, y]) => { let d = 1e9; for (const b of B) d = Math.min(d, Math.hypot(x - b.x, y - b.y - 16) - b.R); return s + Math.max(0, d) ** 2; }, 0);
    // how badly the families stand: how far apart, and every stretch of a dotted line that runs over a name or another globe
    const kin = B => {
      let s = 0; for (const c of B) {
        const p = c.g.P.parent && B.find(x => x.g.id === c.g.P.parent), l = p && kinLine(p, c); if (!p) continue; s += Math.max(0, Math.hypot(c.x - p.x, c.y - p.y) - p.R - c.R) / Math.min(stage.w, view.h);
        if (l) for (let i = 1; i < 12; i++) { const t = i / 12, u = 1 - t, x = u * u * l[0] + 2 * u * t * l[2] + t * t * l[4], y = u * u * l[1] + 2 * u * t * l[3] + t * t * l[5]; if (B.some(b => b !== p && b !== c && Math.hypot(x - b.x, y - b.y) < b.R * 1.15 || Math.abs(x - b.x) < half(b.g) && y > b.y + b.R * 1.05 && y < b.y + b.R * 1.05 + 4 + foot(b.g))) s += .2; }
      }
      return s;
    };
    const settle = (f, start) => {
      const unit = Math.sqrt(area * .24 * f / sum / Math.PI), turn = start * TAU / 9 + 2.2, hand = start % 2 ? -1 : 1; let left = 0;
      const B = G.map((g, i) => { const R = clamp(g.weight * unit, grow ? (tight ? 25 : 34) : 12, Math.min(stage.w, view.h) * .34), th = hand * GOLDEN * i + turn, d = .14 + .34 * Math.sqrt(i / G.length); return { g, R, w: Math.max(R * 1.24, half(g)) + pad, t: R * 1.08 + pad, b: R * 1.05 + 4 + foot(g) + pad, x: stage.x + stage.w * (.5 + Math.cos(th) * d), y: stage.y + stage.h * (.45 + Math.sin(th) * d), th }; }), own = b => b.g.P.parent && B.find(x => x.g.id === b.g.P.parent);
      for (const g of family) { const b = B.find(x => x.g === g), p = own(b); if (p) { const th = b.th + start; b.x = p.x + Math.cos(th) * (p.w + b.w); b.y = p.y + Math.sin(th) * (p.t + b.b) * .6; } }      // a child begins right beside its parent
      for (let k = 0; k < 240; k++) {
        const soft = k < 150 ? 1 - k / 150 : 0; left = 0;
        if (soft) for (const b of B) { const p = own(b); if (p) { b.x += (p.x - b.x) * .04 * soft; b.y += (p.y - b.y) * .015 * soft; } }
        for (let i = 0; i < B.length; i++) for (let j = i + 1; j < B.length; j++) {
          const a = B[i], b = B[j], dx = b.x - a.x || .01, dy = b.y - a.y || .01, ox = a.w + b.w - Math.abs(dx), oy = dy > 0 ? a.b + b.t - dy : b.b + a.t + dy, share = b.R / (a.R + b.R);
          if (ox > 0 && oy > 0) { left = Math.max(left, Math.min(ox, oy)); if (ox < oy) { a.x -= Math.sign(dx) * ox * .55 * share; b.x += Math.sign(dx) * ox * .55 * (1 - share); } else { a.y -= Math.sign(dy) * oy * .55 * share; b.y += Math.sign(dy) * oy * .55 * (1 - share); } }
          else if (soft) { const d = Math.hypot(dx, dy), push = soft * 300 / d; a.x -= dx / d * push * share; a.y -= dy / d * push * share; b.x += dx / d * push * (1 - share); b.y += dy / d * push * (1 - share); }
        }
        for (const b of B) {
          if (away) { const ox = away.x + away.w + b.R * 1.2 + pad - b.x, oy = away.y + away.h + b.t - b.y; if (ox > 0 && oy > 0) { left = Math.max(left, Math.min(ox, oy)); if (ox < oy) b.x += ox; else b.y += oy; } }
          if (away && away.far) { const ox = b.x + b.w + pad - away.far.x, oy = away.far.y + b.t - b.y; if (ox > 0 && oy > 0) { left = Math.max(left, Math.min(ox, oy)); if (ox < oy) b.x -= ox; else b.y += oy; } }      // the switches at the top right
          b.x = clamp(b.x, stage.x + b.w + 6, stage.x + stage.w - b.w - 6); b.y = clamp(b.y, stage.y + b.t, stage.y + stage.h - b.b);
        }
      }
      if (!worst || left < worst.left) worst = { B, left }; return left < 1.5 ? B : null;
    };
    let best = null, first = 0;
    for (let tall = 1; tall < 9 && !best; tall *= grow ? 1.15 : 9) {
      stage = { ...view, h: view.h * tall }; if (tall > 1) for (let y = grid.length ? grid[grid.length - 1][1] + 60 : stage.y; y < stage.y + stage.h; y += 60) for (let x = stage.x + 30; x < stage.x + stage.w; x += 60) grid.push([x, y]);
    for (let f = tall > 1 ? .5 : 1.6; f > .06 && (!best || f > first * .85); f *= .94) for (let s = 0; s < 18; s++) { const B = settle(f, s); if (!B) continue; first = first || f; const h = holes(B) * (1 + 3 * (1 - f / first)) * (1 + kin(B)); if (!best || h < best.h) best = { B, h }; }
    }
    const out = new Map((best || worst).B.map(b => [b.g.id, { x: b.x, y: b.y, R: b.R, a: b.g.P.pale ? .5 : 1 }])); out.extra = best ? Math.max(0, stage.h - view.h) : 0; return out;
  }
  // the family with the newest save first, a child right behind its parent
  ordered() {
    const late = (g, deep = 0) => this.globes.reduce((m, c) => c.P.parent === g.id && deep < 9 ? Math.max(m, late(c, deep + 1)) : m, g.P.savedAt), age = new Map(this.globes.map(g => [g, late(g)])), list = this.globes.slice().sort((a, b) => age.get(b) - age.get(a)), out = [];
    const add = g => { if (out.includes(g)) return; out.push(g); for (const c of list) if (c.P.parent === g.id) add(c); }; for (const g of list) if (!g.P.parent || !this.get(g.P.parent)) add(g); list.forEach(add); return out;
  }
  move(places, ms = 1100) { const come = this.arrive && !RM; this.arrive = false; for (const g of this.globes) { const p = places.get(g.id); if (!p) continue; if (come) { g.x = p.x; g.y = g.by = p.y; g.base = p.R * .84; g.a = 0; } g.from = { x: g.x, y: g.y, R: g.base, a: g.a }; g.to = p; g.t = 0; g.ms = RM || !this.placed ? 0 : ms; } this.placed = true; this.pan = 0; }
  showAll(stage, away, ms, grow) { this.focused = null; const key = grow && [stage.w, stage.h, ...this.globes.map(g => g.id)].join(); if (!key || key !== this.homeKey) { this.places = this.arrange(stage, away, grow); if (key) { this.homeKey = key; this.homePlaces = this.places; } } else this.places = this.homePlaces; this.move(this.places, ms); this.camTo = [0, 0, 0]; return this.places.extra; }
  // a globe that a card on the page showed: it starts from there; clean: the sky was not on show before, so nothing else is seen
  from(id, { x, y, R }, clean) { for (const g of this.globes) { if (clean) g.a = 0; if (g.id === id) { g.a = 1; g.x = x; g.y = g.by = y; g.base = g.R = R; g.scale = 1; g.t = 1; } } this.placed = true; this.pan = 0; this.alone = id; }
  // fly to one globe: it takes its place beside the page; the others stream past, as they would
  focus(id, dock, ms) {
    if (this.alone === id || !this.places) { this.alone = null; this.focused = this.get(id); this.move(new Map(this.globes.map(g => [g.id, g.id === id ? { x: dock.x, y: dock.y, R: dock.R, a: 1 } : { x: g.x, y: g.by, R: g.base, a: 0 }])), ms); this.camTo = [.3, .1, 1]; return; }
    const here = this.places, me = here.get(id), k = dock.R / me.R, out = new Map();
    for (const g of this.globes) { const p = here.get(g.id); out.set(g.id, g.id === id ? { x: dock.x, y: dock.y, R: dock.R, a: 1 } : { x: dock.x + (p.x - me.x) * k * .9, y: dock.y + (p.y - me.y) * k * .9, R: p.R * Math.sqrt(k), a: 0 }); }
    this.focused = this.get(id); this.move(out, ms); this.camTo = [(me.x / innerWidth - .5) * 1.4, (.5 - me.y / innerHeight) * 1.4, 1];
  }
  // which stars are lit: `lit` shine (the lines in view), `only` leaves the rest dim (a filter, a search)
  light(g, lit, only) { g.lit = lit || null; g.only = only || null; g.dirty = true; }
  flash(g, rec, gone) { const n = g.byRec.get(rec.id); if (n) { n.boom = performance.now(); n.gone = !!gone; g.dirty = true; } }

  // ---------------------------------------------------------------- a globe on a page
  // A small canvas on a page (<canvas data-globe="the project">) shows that project's live globe. The one sky draws it on its
  // own board and the picture is copied over in the same moment, so the globe scrolls with its card, is cut by the card's
  // corners and stands on dark and on light pages alike. data-live: it keeps turning while it can be seen; without it the
  // picture is drawn again only when the project changed.
  adopt(list) {
    const was = new Map(this.cells.map(c => [c.el, c])); if (this.eye) this.eye.disconnect(); this.eye = new IntersectionObserver(es => { for (const e of es) { const c = this.cells.find(x => x.el === e.target); if (c) c.seen = e.isIntersecting; } }, { rootMargin: '60px' });
    this.cells = list.map(el => was.get(el) || { el, x: el.getContext('2d'), g: this.get(el.dataset.globe), seen: true, stamp: -1, live: el.dataset.live !== undefined }).filter(c => c.g); for (const c of this.cells) this.eye.observe(c.el);
    if (this.cells.some(c => c.stamp < 0)) { const now = performance.now(); this.paint(now, true); if (!this.offstage) this.frame(now); }      // before the page is shown, so no card is ever empty; the board is the sky's own, so the sky is drawn over it at once
  }
  // where the globe stands on its canvas: a cover shows it at its right end, as big as its memory; a small one fills its canvas
  spot(c, w, h) { const top = Math.max(...this.globes.map(g => g.weight)), k = .74 + .26 * c.g.weight / top; return c.el.dataset.live === 'cover' ? { x: w - h * .66, y: h * .5, R: h * .37 * k } : c.live ? { x: w / 2, y: h / 2, R: Math.min(w, h) * .335 } : { x: w / 2, y: h / 2, R: w * .39 }; }
  // the small face of a project in a menu or a list: a clean little planet in the project's own shade of blue, with its sun,
  // one orbit and its largest topics as stars. The thousand stars of the globe would only be noise at this size
  tiny(c) {
    const g = c.g, s = c.el.clientWidth, dpr = Math.min(3, Math.max(2, devicePixelRatio || 1)), X = c.x, W = Math.round(s * dpr), m = s / 2, R = s * .335, hue = HUES[g.P.index % HUES.length]; if (!s) return; c.stamp = g.stamp; if (c.el.width !== W) { c.el.width = W; c.el.height = W; }
    X.setTransform(dpr, 0, 0, dpr, 0, 0); X.clearRect(0, 0, s, s); X.globalAlpha = g.P.pale ? .55 : 1; const line = Math.max(1, s * .042);
    const orbit = (from, to) => { X.beginPath(); X.ellipse(m, m, s * .475, s * .17, -.42, from, to); X.strokeStyle = c.tone > 1 ? `hsl(${hue} 75% 86% / .85)` : `hsl(${hue} 42% 46% / .9)`; X.lineWidth = line; X.stroke(); }; orbit(Math.PI, TAU);
    const ball = X.createRadialGradient(m - R * .42, m - R * .5, R * .05, m, m, R * 1.02); ball.addColorStop(0, `hsl(${hue} 74% 72%)`); ball.addColorStop(.42, `hsl(${hue} 62% 46%)`); ball.addColorStop(1, `hsl(${hue} 60% 21%)`); X.beginPath(); X.arc(m, m, R, 0, TAU); X.fillStyle = ball; X.fill();
    const sun = X.createRadialGradient(m, m, 0, m, m, R * .74); sun.addColorStop(0, '#FFF6DC'); sun.addColorStop(.3, '#FFDC8E'); sun.addColorStop(.46, 'rgba(255,205,110,.5)'); sun.addColorStop(1, 'rgba(255,200,100,0)'); X.beginPath(); X.arc(m, m, R * .74, 0, TAU); X.fillStyle = sun; X.fill();
    if (s > 20) for (const t of g.topics.slice(0, 5)) { const [a, b] = t.c, d = Math.hypot(a, b) || 1, k = R * (.62 + .2 * (1 - Math.min(1, d))); X.beginPath(); X.arc(m + a / d * k, m - b / d * k, Math.max(.8, s * .034), 0, TAU); X.fillStyle = 'rgba(240,246,255,.92)'; X.fill(); }
    X.beginPath(); X.arc(m, m, R - line / 2, 0, TAU); X.strokeStyle = `hsl(${hue} 90% 88% / .3)`; X.lineWidth = line * .8; X.stroke(); orbit(0, Math.PI); X.globalAlpha = 1;
  }
  paint(now, all) {
    const gl = this.gl, X = this.flat, dpr = Math.min(2, devicePixelRatio || 1), young = now - this.born < 5200, due = [];
    for (const c of this.cells) {
      if (!c.live) { const tone = (c.g.P.pale ? 1 : 0) + (document.documentElement.dataset.paper !== 'day' || c.el.closest('#rail') ? 2 : 0); if (all ? c.stamp !== c.g.stamp || c.tone !== tone : c.seen && c.tone !== tone) { c.tone = tone; this.tiny(c); } continue; }
      if (!all && (!c.seen || !(!RM ? young || c.g === this.near || now - (c.last || 0) > 62 : c.stamp !== c.g.stamp || young && now - (c.last || 0) > 140))) continue; const w = c.el.clientWidth, h = c.el.clientHeight; if (!w || !h) continue;
      c.w = w; c.h = h; c.W = Math.round(w * dpr); c.H = Math.round(h * dpr); c.stamp = c.g.stamp; c.last = now; due.push(c);
    }
    if (!due.length) return; const intro = RM ? 9 : (now - this.born) / 1500;
    // the board: as large as the sky when that is on show, else just as large as these pictures need
    if (this.offstage) { const wide = Math.max(1200, ...due.map(c => c.W)); let x = 0, y = 0, row = 0; for (const c of due) { if (x + c.W > wide) { x = 0; y += row; row = 0; } x += c.W; row = Math.max(row, c.H); } const tall = Math.min(4096, y + row); if (this.canvas.width < wide || this.canvas.height < tall || this.canvas.width > wide * 2) { this.canvas.width = wide; this.canvas.height = Math.max(tall, 400); } }
    const W = this.canvas.width, H = this.canvas.height;
    while (due.length) {
      const set = []; let x = 0, y = 0, row = 0; while (due.length) { const c = due[0]; if (x + c.W > W) { x = 0; y += row; row = 0; } if (y + c.H > H && set.length) break; c.X = x; c.Y = y; x += c.W; row = Math.max(row, c.H); set.push(due.shift()); }
      if (gl) { gl.disable(gl.SCISSOR_TEST); gl.viewport(0, 0, W, H); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT); gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA); gl.enable(gl.SCISSOR_TEST); } else { X.setTransform(1, 0, 0, 1, 0, 0); X.clearRect(0, 0, W, H); }
      for (const c of set) {
        const g = c.g, at = this.spot(c, c.w, c.h), kept = [g.x, g.y, g.R, g.a], cover = c.el.dataset.live === 'cover'; Object.assign(g, { x: c.X / dpr + at.x, y: c.Y / dpr + at.y, R: at.R * (g === this.near && c.live ? g.scale : 1), a: g.P.pale ? .55 : 1 });
        this.small = true; if (gl) { gl.scissor(c.X, H - c.Y - c.H, c.W, c.H); if (cover) { gl.viewport(c.X, H - c.Y - c.H, c.W, c.H); this.stars(c.W, c.H, dpr, 90, .7 + g.P.index * .31); gl.viewport(0, 0, W, H); } this.draw(g, W, H, dpr, clamp(intro)); }
        else { X.save(); X.beginPath(); X.rect(c.X, c.Y, c.W, c.H); X.clip(); X.scale(dpr, dpr); this.plain(g, clamp(intro)); X.restore(); }
        [g.x, g.y, g.R, g.a] = kept; this.small = false;
      }
      if (gl) { gl.disable(gl.SCISSOR_TEST); gl.bindVertexArray(null); }
      for (const c of set) { if (c.el.width !== c.W || c.el.height !== c.H) { c.el.width = c.W; c.el.height = c.H; } else c.x.clearRect(0, 0, c.W, c.H); c.x.drawImage(this.canvas, c.X, c.Y, c.W, c.H, 0, 0, c.W, c.H); }
    }
  }
  stars(W, H, dpr, n, shift = 0) { const gl = this.gl, st = this.prog.stars; gl.useProgram(st.p); gl.uniform2f(st.u.uRes, W, H); gl.uniform3f(st.u.uCam, this.cam[0] + shift, this.cam[1] + shift * .6, this.cam[2]); gl.uniform1f(st.u.uT, RM ? 0 : this.time); gl.uniform1f(st.u.uDpr, dpr); gl.bindVertexArray(this.starVAO); gl.drawArrays(gl.POINTS, 0, n); }

  // one step of a globe: where it stands, how it turns, which stars shine. True while something on it changes
  step(g, now, dt, T, intro) {
    if (g.t < 1 && g.to) { g.t = g.ms ? Math.min(1, g.t + dt / g.ms) : 1; const e = ease(g.t); g.x = lerp(g.from.x, g.to.x, e); g.by = lerp(g.from.y, g.to.y, e); g.base = Math.exp(lerp(Math.log(Math.max(1, g.from.R)), Math.log(g.to.R), e)); g.a = lerp(g.from.a, g.to.a, g.to.a > g.from.a ? e : Math.min(1, e * 1.7)); }
    const size = (this.T == null ? 1 : g.grown(this.T)) * (g === this.near ? 1.05 : 1) * (g === this.focused ? this.zoom : 1); g.scale += (size - g.scale) * (RM ? 1 : 1 - Math.exp(-dt / 140)); g.R = g.base * g.scale; g.y = g.by - this.pan;
    const drop = g.to && g.to.drop || g.R * 1.05 + 6; g.drop = g.drop ? g.drop + (drop - g.drop) * (RM || !g.ms ? 1 : 1 - Math.exp(-dt / 160)) : drop;
    if (g.goal) { const k = RM ? 1 : 1 - Math.exp(-dt / 230); g.yaw += (g.goal.yaw - g.yaw) * k; g.pitch += (g.goal.pitch - g.pitch) * k; if (Math.abs(g.goal.yaw - g.yaw) < .002 && Math.abs(g.goal.pitch - g.pitch) < .002) g.rest = now; if (g.rest && !g.hold) g.goal = null; g.rest = 0; }
    else if (!g.held) { g.yaw += g.vy * dt; g.pitch = clamp(g.pitch + g.vp * dt, -1.2, 1.2); g.vy *= Math.exp(-dt / 500); g.vp *= Math.exp(-dt / 500); if (!RM && !g.still && !g.cut) g.yaw += dt * .000045; }
    if (!this.offstage && (g.t < 1 || g.held || g.goal && Math.abs(g.goal.yaw - g.yaw) + Math.abs(g.goal.pitch - g.pitch) > .003 || Math.abs(g.vy) + Math.abs(g.vp) > 1e-5 || Math.abs(size - g.scale) > .002)) this.busy = true;
    let moving = g.dirty; g.dirty = false; if (g.cut && g.cut.step(dt)) { moving = true; if (!g.cut.k && !g.cut.to) this.shut(g); } const soft = 1 - Math.exp(-dt / 150);
    for (const n of g.nodes) {
      const rec = n.rec, here = n.at <= T && !(rec && rec.state === 'deleted') && intro > n.wait * .8; let on = here ? 1 : 0, hi = rec && g.lit && g.lit.has(rec.id) ? .55 : 0, dim = g.only ? (rec && g.only.has(rec.id) ? 0 : 1) : 0;
      if (rec && g.hot === rec.id) { hi = 1.5; dim = 0; }
      if (n.boom) { const k = (now - n.boom) / 750; if (k < 1) { hi = Math.sin(k * Math.PI) * 2.4; on = n.gone ? 1 : on; dim = 0; moving = true; } else n.boom = 0; }
      const a = n.on + (on - n.on) * soft, b = n.hi + (hi - n.hi) * soft, c = n.dim + (dim - n.dim) * soft;
      if (Math.abs(a - n.on) + Math.abs(b - n.hi) + Math.abs(c - n.dim) > .0008) moving = true; n.on = a; n.hi = b; n.dim = c;
    }
    if (moving) { g.stamp = (g.stamp || 0) + 1; g.stale = true; } return moving;
  }
  // its stars and lines as they shine now, handed to the graphics chip
  load(g) {
    if (!g.stale) return; g.stale = false; const gl = this.gl;
    const c = g.cut, moved = n => c && c.where.has(n), away = c ? 1 - soft(0, .2, c.k) : 1;
    g.nodes.forEach((n, i) => { g.live[i * 3] = moved(n) ? 0 : n.on; g.live[i * 3 + 1] = n.hi; g.live[i * 3 + 2] = n.dim; }); gl.bindBuffer(gl.ARRAY_BUFFER, g.liveBuf); gl.bufferSubData(gl.ARRAY_BUFFER, 0, g.live);
    g.lines.forEach(([a, b], i) => { g.web[i] = Math.min(a.on, b.on) * (a.rec && b.rec ? 1 : .55) * (1 - .8 * Math.max(a.dim, b.dim)) * (1 + .5 * Math.min(1, a.hi + b.hi)) * (moved(a) || moved(b) ? away : 1); }); gl.bindBuffer(gl.ARRAY_BUFFER, g.web.buf); gl.bufferSubData(gl.ARRAY_BUFFER, 0, g.web);
  }

  frame(now) {
    const gl = this.gl, X = this.flat, dt = Math.min(60, now - (this.last || now)); this.last = now; this.time += dt / 1000; this.busy = now - this.born < 4000;
    for (let i = 0; i < 3; i++) this.cam[i] += (this.camTo[i] - this.cam[i]) * (RM ? 1 : 1 - Math.exp(-dt / 420));
    const T = this.T == null ? Infinity : this.T, intro = RM ? 9 : (now - this.born) / 1500; for (const g of this.globes) if (this.step(g, now, dt, T, intro) && !this.offstage && g.a > .004) this.busy = true;
    if (this.cells.length) this.paint(now);
    if (!this.offstage) {
      const dpr = Math.min(2, devicePixelRatio || 1), w = this.canvas.clientWidth, h = this.canvas.clientHeight, W = Math.round(w * dpr), H = Math.round(h * dpr); if (this.canvas.width !== W || this.canvas.height !== H) { this.canvas.width = W; this.canvas.height = H; }
      if (X) { X.setTransform(dpr, 0, 0, dpr, 0, 0); X.clearRect(0, 0, w, h); }
      else { gl.viewport(0, 0, W, H); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT); gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA); this.stars(W, H, dpr, 520); }
      for (const g of this.globes.slice().sort((a, b) => a.R - b.R)) { if (g.a < .004 || g.x + g.R * 1.9 < 0 || g.x - g.R * 1.9 > w || g.y + g.R * 1.9 < 0 || g.y - g.R * 1.9 > h) continue; if (X) this.plain(g, clamp(intro)); else this.draw(g, W, H, dpr, clamp(intro)); }
      if (gl) gl.bindVertexArray(null);
    }
    this.calm = !this.busy && !this.eager; this.onFrame(now);
  }
  // without WebGL 2 (an old browser, a blocked graphics chip): the same globes, drawn plainly
  plain(g, intro) {
    const X = this.flat, { x, y, R } = g, ps = clamp(R / 215, .3, 2.2) ** .62, ink = (c, a) => `rgba(${c.map(v => Math.round(v * 255)).join()},${a})`, disc = (px, py, r, fill) => { X.beginPath(); X.arc(px, py, r, 0, TAU); X.fillStyle = fill; X.fill(); };
    X.save(); X.globalAlpha = g.a;
    const ring = front => { for (const name of new Set(g.P.apps.map(a => RING_OF[a]))) { X.beginPath(); let on = false; for (let i = 0; i <= 90; i++) { const s = g.screen(ringPoint(name, TAU * i / 90), true); if (s.z >= 0 === front) { on ? X.lineTo(s.x, s.y) : X.moveTo(s.x, s.y); on = true; } else on = false; } X.strokeStyle = `rgba(183,201,235,${front ? .5 : .2})`; X.lineWidth = 1; X.stroke(); }
      for (const app of g.P.apps) { const s = this.appPlace(g, app); if (s.z >= 0 === front) disc(s.x, s.y, Math.max(2, 6 * ps), 'rgba(232,237,245,.95)'); } };
    ring(false); const shade = X.createRadialGradient(x - R * .45, y - R * .5, R * .1, x, y, R); shade.addColorStop(0, '#33528F'); shade.addColorStop(.6, '#1A2D55'); shade.addColorStop(1, '#0F1A36'); disc(x, y, R, shade);
    X.beginPath(); X.arc(x, y, R, 0, TAU); X.strokeStyle = 'rgba(110,150,225,.45)'; X.stroke();
    if (R > 60 && (g === this.focused ? this.web : 'web') === 'web') { X.beginPath(); for (const [a, b] of g.lines) if (a.on > .5 && b.on > .5) { const p = g.screen(a.p), q = g.screen(b.p); if (p.z > 0 && q.z > 0) { X.moveTo(p.x, p.y); X.lineTo(q.x, q.y); } } X.strokeStyle = 'rgba(128,173,230,.28)'; X.lineWidth = .8; X.stroke(); }
    const cut = this.small ? null : g.cut; if (cut) this.plainIn(g, X, disc, ink, false); disc(x, y, R * .15 * Math.max(.1, intro), '#FFE9B0'); if (cut) this.plainIn(g, X, disc, ink, true);
    for (const n of g.nodes) {
      if (n.on < .02 || cut && cut.where.has(n)) continue; const s = g.screen(n.p); if (s.z < 0) continue; const [size, c, k] = n.rec ? lookOf(n.rec) : [1.5, SOFT, 5], r = Math.max(.6, size * ps * (1 + n.hi * .32)), a = n.on * (.5 + .5 * clamp(s.z * 2)) * (1 - .86 * n.dim) * (k === 5 ? .5 : 1);
      if (n.hi > .1) disc(s.x, s.y, r * 2.6, ink(c, a * .3)); if (k === 2 || k === 3 || k === 4) { X.beginPath(); X.arc(s.x, s.y, k === 4 ? r * 1.7 : r, 0, TAU); X.strokeStyle = k === 4 ? `rgba(255,212,97,${a})` : ink(c, a); X.lineWidth = Math.max(1, r * .3); X.stroke(); } if (k !== 2) disc(s.x, s.y, k === 3 ? r * .55 : k === 4 ? r * .8 : r, ink(c, a));
    }
    ring(true); X.restore();
  }
  draw(g, W, H, dpr, intro) {
    this.load(g); const gl = this.gl, M = g.matrix(), EYE = [1, 0, 0, 0, 1, 0, 0, 0, 1], cx = g.x * dpr, cy = H - g.y * dpr, R = g.R * dpr, ps = Math.min(Math.pow(clamp(g.R / 215, .3, 2.2), .62), Math.max(.3, g.R * Math.sqrt(12.57 / g.nodes.length) * .08)), show = clamp((g.R - 26) / 30);
    const use = (name, turn) => { const { p, u } = this.prog[name]; gl.useProgram(p); gl.uniform2f(u.uRes, W, H); gl.uniform2f(u.uC, cx, cy); gl.uniform1f(u.uR, R); if (u.uM) gl.uniformMatrix3fv(u.uM, false, turn ? M : EYE); return u; };
    const lines = (seg, side, turn, col, a, w, clear = 0, size = 1, own = null) => { const u = use('lines', turn); if (own) gl.uniformMatrix3fv(u.uM, false, own); gl.uniform1f(u.uR, R * size); gl.uniform1f(u.uE, R); gl.uniform1f(u.uClear, clear); gl.uniform1f(u.uSide, side); gl.uniform1f(u.uTurn, turn ? 1 : 0); gl.uniform3f(u.uCol, ...col); gl.uniform1f(u.uA, a * g.a); gl.uniform1f(u.uW, w * dpr); gl.bindVertexArray(seg.v); gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, seg.n); };
    const dots = (v, n, side, turn, a, within, clear = 0) => { const u = use('dots', turn); gl.uniform1f(u.uSide, side); gl.uniform1f(u.uA, a * g.a); gl.uniform1f(u.uPS, within ? Math.pow(clamp(g.R / 215, .3, 2.2), .62) : ps); gl.uniform1f(u.uIn, within ? 1 : 0); gl.uniform1f(u.uClear, clear); gl.uniform1f(u.uDpr, dpr); gl.uniform1f(u.uT, RM ? 0 : this.time); gl.bindVertexArray(v); gl.drawArrays(gl.POINTS, 0, n); };
    const riders = (side, a) => { const u = this.prog.dots.u; use('dots', false); gl.uniform1f(u.uR, R * wide); gl.uniform1f(u.uSide, side); gl.uniform1f(u.uA, a * g.a); gl.uniform1f(u.uPS, ps); gl.uniform1f(u.uIn, 0); gl.uniform1f(u.uClear, 0); gl.uniform1f(u.uDpr, dpr); gl.uniform1f(u.uT, RM ? 0 : this.time); gl.bindVertexArray(g.rideVAO); gl.drawArrays(gl.POINTS, 0, g.riders); };
    const body = part => { const u = use('body', true); gl.uniform1f(u.uA, g.a * (part ? Math.min(1, intro * 4) : 1)); gl.uniform1f(u.uRise, Math.max(.08, 1 - Math.pow(1 - intro, 3))); gl.uniform1f(u.uPart, part); gl.uniform1f(u.uWake, g.P.live.length > 0 && !RM ? .5 + .5 * Math.sin(this.time * 1.6) : 0); gl.bindVertexArray(this.quadVAO); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4); };
    // the apps and their checkpoints, slowly round their orbits
    const c = this.small ? null : g.cut, glass = c ? c.lit[1] : 1, clear = c ? .74 * c.glow * (c.only === 1 ? 0 : 1) : 0, wide = this.ringSize(g), rings = [...new Set(g.P.apps.map(a => RING_OF[a]))]; let k = 0; if (c) this.inner(c);
    for (const app of g.P.apps) {
      const t = RIDE[app] + (RM ? 0 : this.time * .006) + g.P.index * .7, left = Math.min(22, Math.round(g.P.checkpoints / 40)), on = intro;
      g.ride.set([...ringPoint(RING_OF[app], t), ...WHITE, 7, 6.2, on, 0, 0], k++ * 11);
      for (let i = 0; i < 22; i++) g.ride.set([...ringPoint(RING_OF[app], t - .22 - i * .085), .84, .89, .97, 6, 3.4, i < left ? on * (1 - i / 28) : 0, 0, 0], k++ * 11);
    }
    gl.bindBuffer(gl.ARRAY_BUFFER, g.rideBuf); gl.bufferSubData(gl.ARRAY_BUFFER, 0, g.ride);
    const orbit = [.72, .79, .92], web = [.5, .68, .9], ow = clamp(g.R / 190, .8, 1.5), mw = clamp(g.R / 260, .7, 1.25);
    for (const r of rings) lines(this.ringVAO[r], -1, false, orbit, .42 * show, ow, 0, wide); riders(-1, 1.6 * show);
    body(0); const own = g === this.focused ? this.web : 'web', net = side => own === 'web' ? lines(g.mesh, side, true, web, .5 * show * intro * glass, mw, clear) : own === 'trails' && lines(g.trails, side, true, [1, .86, .62], .55 * show * intro * glass, mw, clear);
    const within = side => { if (!c) return; lines(c.rings, side, true, [1, .82, .46], .62 * c.glow * c.lit[3], mw, 0, 1, c.V); if (c.thread.n) lines(c.thread, side, true, [1, .84, .62], .30 * c.glow * c.lit[2], mw, 0, 1, c.G); dots(c.vao, c.list.length, side, false, 1, true); };
    net(-1); dots(g.dots, g.nodes.length, -1, true, glass, false, clear); within(-1); body(1);
    within(1); net(1); dots(g.dots, g.nodes.length, 1, true, glass, false, clear);
    for (const r of rings) lines(this.ringVAO[r], 1, false, orbit, .5 * show, ow, 0, wide); riders(1, show);
  }
  // while a globe is looked into, the orbits draw a little closer, so the names of the layers have room
  ringSize(g) { return g.cut && !this.small ? 1 - .15 * soft(0, .8, g.cut.k) : 1; }
  appPlace(g, app) { const p = ringPoint(RING_OF[app], RIDE[app] + (RM ? 0 : this.time * .006) + g.P.index * .7), s = g.screen(p, true), k = this.ringSize(g); return { x: g.x + (s.x - g.x) * k, y: g.y + (s.y - g.y) * k, z: s.z }; }
  globeAt(x, y) { let best = null, d0 = 1e9; for (const g of this.globes) { if (g.a < .4) continue; const d = Math.hypot(x - g.x, y - g.y) / Math.max(g.R * 1.12, 34); if (d < 1 && d < d0) { d0 = d; best = g; } } return best; }
  // the point under the pointer: a memory, or a checkpoint within the globe. Where the glass clears, what is inside comes first
  starAt(g, x, y, reach = 13) {
    let best = null, d0 = reach; const c = g.cut && g.cut.k > .8 ? g.cut : null, near = (s, n, less) => { const d = Math.hypot(x - s.x, y - s.y) + less; if (d < d0) { d0 = d; best = n; } }, veil = c ? 7 * (1 - soft(.3, .86, Math.hypot(x - g.x, y - g.y) / g.R)) : 0;
    if (c) for (const m of c.list) if ((m.n || m.cp) && m.on > .3) near(m, m.n || m, 0);
    if (!c || c.lit[1] > .6) for (const n of g.nodes) { if (!n.rec || n.on < .5 || (g.only && !g.only.has(n.rec.id)) || c && c.where.has(n)) continue; const s = g.screen(n.p); if (s.z > .05) near(s, n, veil); }
    return best;
  }
}
