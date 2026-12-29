/* A WebGL scatter plot for tens of thousands of points: pan, zoom, hover, click,
   box and lasso selection, weighted density shading and collision-free labels.
   Data coordinates are in [-1, 1]; callers pass colors, sizes and draw order. */
window.AmigoScatter = (() => {
  const VERTEX = `attribute vec2 a_pos;attribute vec4 a_color;attribute float a_size;
    uniform vec2 u_center;uniform float u_scale;uniform vec2 u_size;uniform float u_ratio;varying vec4 v_color;
    void main(){vec2 p=(a_pos-u_center)*u_scale*2.0/u_size;gl_Position=vec4(p,0.0,1.0);gl_PointSize=a_size*u_ratio;v_color=a_color;}`;
  const FRAGMENT = `precision mediump float;varying vec4 v_color;
    void main(){vec2 c=gl_PointCoord*2.0-1.0;float r=dot(c,c);if(r>1.0)discard;float edge=1.0-smoothstep(0.7,1.0,r);gl_FragColor=vec4(v_color.rgb,v_color.a*edge);}`;

  function compile(gl, type, source) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source); gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
    return shader;
  }

  // Point-in-polygon by ray casting; polygon is [[x, y], ...] in screen pixels.
  function inside(x, y, polygon) {
    let hit = false;
    for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i++) {
      const [xi, yi] = polygon[i], [xj, yj] = polygon[j];
      if ((yi > y) !== (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi) + xi) hit = !hit;
    }
    return hit;
  }

  // Three box blurs in each direction approximate a Gaussian kernel.
  function blur(values, width, height, radius) {
    let source = values;
    for (let pass = 0; pass < 6; pass++) {
      const out = new Float32Array(source.length), vertical = pass % 2 === 1;
      for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
        let sum = 0, n = 0;
        for (let d = -radius; d <= radius; d++) {
          const xx = vertical ? x : x + d, yy = vertical ? y + d : y;
          if (xx < 0 || yy < 0 || xx >= width || yy >= height) continue;
          sum += source[yy * width + xx]; n++;
        }
        out[y * width + x] = sum / n;
      }
      source = out;
    }
    return source;
  }

  function create({container, gl: glCanvas, density: densityCanvas, overlay, onHover, onClick, onOpen, onSelect, onView}) {
    const gl = glCanvas.getContext('webgl', {antialias: true, preserveDrawingBuffer: true, premultipliedAlpha: false});
    if (!gl) throw new Error('This browser cannot draw WebGL; the landscape needs it.');
    const program = gl.createProgram();
    gl.attachShader(program, compile(gl, gl.VERTEX_SHADER, VERTEX));
    gl.attachShader(program, compile(gl, gl.FRAGMENT_SHADER, FRAGMENT));
    gl.linkProgram(program); gl.useProgram(program);
    const at = name => gl.getAttribLocation(program, name), un = name => gl.getUniformLocation(program, name);
    const buffers = {pos: gl.createBuffer(), color: gl.createBuffer(), size: gl.createBuffer()};
    gl.enable(gl.BLEND); gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    const ctx = overlay.getContext('2d'), dctx = densityCanvas.getContext('2d');
    let width = 1, height = 1, ratio = window.devicePixelRatio || 1;
    let xs = new Float32Array(0), ys = new Float32Array(0), ids = new Int32Array(0), count = 0;
    let grid = new Map(), cell = 0.02;
    let view = {x: 0, y: 0, k: 300};
    let labels = [], densityWeights = null, densityColor = [40, 60, 160], focus = -1, rings = [];
    let tool = 'pan', drag = null, frame = 0;

    const toScreen = (x, y) => [(x - view.x) * view.k + width / 2, height / 2 - (y - view.y) * view.k];
    const toData = (sx, sy) => [(sx - width / 2) / view.k + view.x, (height / 2 - sy) / view.k + view.y];

    function resize() {
      ratio = window.devicePixelRatio || 1;
      width = container.clientWidth || 1; height = container.clientHeight || 1;
      for (const canvas of [glCanvas, densityCanvas, overlay]) { canvas.width = Math.round(width * ratio); canvas.height = Math.round(height * ratio); }
      draw();
    }

    // Points: xs/ys hold every point of the dataset; ids lists the visible ones in draw order.
    function setPoints(allX, allY, visible) {
      xs = allX; ys = allY; ids = visible; count = visible.length;
      grid = new Map();
      for (let n = 0; n < count; n++) {
        const i = visible[n], key = Math.floor(allX[i] / cell) + ',' + Math.floor(allY[i] / cell);
        (grid.get(key) || grid.set(key, []).get(key)).push(i);
      }
      const pos = new Float32Array(count * 2);
      for (let n = 0; n < count; n++) { pos[2 * n] = allX[visible[n]]; pos[2 * n + 1] = allY[visible[n]]; }
      gl.bindBuffer(gl.ARRAY_BUFFER, buffers.pos); gl.bufferData(gl.ARRAY_BUFFER, pos, gl.STATIC_DRAW);
    }

    // colors: RGBA bytes, sizes: CSS pixels, both in the visible draw order.
    function setStyle(colors, sizes) {
      gl.bindBuffer(gl.ARRAY_BUFFER, buffers.color); gl.bufferData(gl.ARRAY_BUFFER, colors, gl.STATIC_DRAW);
      gl.bindBuffer(gl.ARRAY_BUFFER, buffers.size); gl.bufferData(gl.ARRAY_BUFFER, sizes, gl.STATIC_DRAW);
      draw();
    }

    function nearest(sx, sy, radius = 8) {
      const [x, y] = toData(sx, sy), reach = radius / view.k;
      let best = -1, bestDistance = reach * reach;
      const span = Math.ceil(reach / cell);
      const cx = Math.floor(x / cell), cy = Math.floor(y / cell);
      for (let gx = cx - span; gx <= cx + span; gx++) for (let gy = cy - span; gy <= cy + span; gy++) {
        for (const i of grid.get(gx + ',' + gy) || []) {
          const d = (xs[i] - x) ** 2 + (ys[i] - y) ** 2;
          if (d <= bestDistance) { best = i; bestDistance = d; }
        }
      }
      return best;
    }

    function within(test) {
      const hits = [];
      for (let n = 0; n < count; n++) { const i = ids[n], [sx, sy] = toScreen(xs[i], ys[i]); if (test(sx, sy)) hits.push(i); }
      return hits;
    }

    function drawDensity() {
      dctx.setTransform(1, 0, 0, 1, 0, 0); dctx.clearRect(0, 0, densityCanvas.width, densityCanvas.height);
      if (!densityWeights) return;
      const step = 4, gw = Math.ceil(width / step), gh = Math.ceil(height / step), bins = new Float32Array(gw * gh);
      for (let n = 0; n < count; n++) {
        const i = ids[n], w = densityWeights[i];
        if (!w) continue;
        const [sx, sy] = toScreen(xs[i], ys[i]), bx = Math.floor(sx / step), by = Math.floor(sy / step);
        if (bx >= 0 && by >= 0 && bx < gw && by < gh) bins[by * gw + bx] += w;
      }
      const smooth = blur(bins, gw, gh, 3);
      let max = 0; for (const v of smooth) if (v > max) max = v;
      if (!max) return;
      const image = new ImageData(gw, gh), [r, g, b] = densityColor;
      for (let p = 0; p < smooth.length; p++) {
        const v = Math.pow(smooth[p] / max, 0.7);
        image.data[4 * p] = r; image.data[4 * p + 1] = g; image.data[4 * p + 2] = b; image.data[4 * p + 3] = Math.round(200 * v);
      }
      const small = document.createElement('canvas'); small.width = gw; small.height = gh;
      small.getContext('2d').putImageData(image, 0, 0);
      dctx.imageSmoothingEnabled = true;
      dctx.drawImage(small, 0, 0, densityCanvas.width, densityCanvas.height);
    }

    function drawOverlay() {
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0); ctx.clearRect(0, 0, width, height);
      ctx.lineWidth = 1.5;
      for (const ring of rings) {
        const [sx, sy] = toScreen(xs[ring], ys[ring]);
        ctx.strokeStyle = 'rgba(0,23,79,.85)'; ctx.beginPath(); ctx.arc(sx, sy, 4.5, 0, 2 * Math.PI); ctx.stroke();
      }
      if (focus >= 0) {
        const [sx, sy] = toScreen(xs[focus], ys[focus]);
        ctx.lineWidth = 3; ctx.strokeStyle = '#f3c84b'; ctx.beginPath(); ctx.arc(sx, sy, 9, 0, 2 * Math.PI); ctx.stroke();
        ctx.lineWidth = 1.5; ctx.strokeStyle = '#00174f'; ctx.beginPath(); ctx.arc(sx, sy, 11, 0, 2 * Math.PI); ctx.stroke();
      }
      const placed = [];
      for (const label of labels) {
        const [sx, sy] = toScreen(label.x, label.y);
        if (sx < -50 || sy < -20 || sx > width + 50 || sy > height + 20) continue;
        ctx.font = `${label.weight || 600} ${label.size || 12}px Lato, Helvetica, Arial, sans-serif`;
        const w = ctx.measureText(label.text).width, h = (label.size || 12) + 2, box = [sx - w / 2 - 2, sy - h / 2, w + 4, h];
        if (placed.some(o => box[0] < o[0] + o[2] && o[0] < box[0] + box[2] && box[1] < o[1] + o[3] && o[1] < box[1] + box[3])) continue;
        placed.push(box);
        ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.lineJoin = 'round';
        ctx.lineWidth = 3.5; ctx.strokeStyle = 'rgba(255,255,255,.92)'; ctx.strokeText(label.text, sx, sy);
        ctx.fillStyle = label.color || '#00174f'; ctx.fillText(label.text, sx, sy);
      }
      if (drag?.mode === 'box') {
        const [x0, y0] = drag.start, [x1, y1] = drag.end;
        ctx.fillStyle = 'rgba(66,82,175,.12)'; ctx.strokeStyle = '#4252af'; ctx.lineWidth = 1;
        ctx.fillRect(Math.min(x0, x1), Math.min(y0, y1), Math.abs(x1 - x0), Math.abs(y1 - y0));
        ctx.strokeRect(Math.min(x0, x1), Math.min(y0, y1), Math.abs(x1 - x0), Math.abs(y1 - y0));
      }
      if (drag?.mode === 'lasso' && drag.path.length > 1) {
        ctx.beginPath(); drag.path.forEach(([x, y], n) => n ? ctx.lineTo(x, y) : ctx.moveTo(x, y)); ctx.closePath();
        ctx.fillStyle = 'rgba(66,82,175,.12)'; ctx.fill(); ctx.strokeStyle = '#4252af'; ctx.lineWidth = 1; ctx.stroke();
      }
    }

    function render() {
      frame = 0;
      gl.viewport(0, 0, glCanvas.width, glCanvas.height);
      gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);
      if (count) {
        gl.uniform2f(un('u_center'), view.x, view.y); gl.uniform1f(un('u_scale'), view.k);
        gl.uniform2f(un('u_size'), width, height); gl.uniform1f(un('u_ratio'), ratio);
        for (const [name, buffer, size, type, normalized] of [['a_pos', buffers.pos, 2, gl.FLOAT, false], ['a_color', buffers.color, 4, gl.UNSIGNED_BYTE, true], ['a_size', buffers.size, 1, gl.FLOAT, false]]) {
          gl.bindBuffer(gl.ARRAY_BUFFER, buffer); gl.enableVertexAttribArray(at(name)); gl.vertexAttribPointer(at(name), size, type, normalized, 0, 0);
        }
        gl.drawArrays(gl.POINTS, 0, count);
      }
      drawDensity(); drawOverlay();
    }
    function draw() { if (!frame) frame = requestAnimationFrame(render); }

    function fit(points = ids) {
      if (!points.length) return;
      // The central 99% of points: a few stray terms should not shrink the whole map.
      const px = Array.from(points, i => xs[i]).sort((a, b) => a - b), py = Array.from(points, i => ys[i]).sort((a, b) => a - b);
      const cut = points.length >= 200 ? Math.floor(points.length * 0.005) : 0, last = points.length - 1 - cut;
      const x0 = px[cut], x1 = px[last], y0 = py[cut], y1 = py[last];
      const spanX = Math.max(x1 - x0, 0.02), spanY = Math.max(y1 - y0, 0.02);
      view = {x: (x0 + x1) / 2, y: (y0 + y1) / 2, k: Math.min(width / spanX, height / spanY) * 0.9};
      draw(); onView?.(view);
    }
    function zoom(factor, sx = width / 2, sy = height / 2) {
      const [x, y] = toData(sx, sy);
      view.k = Math.max(20, Math.min(view.k * factor, 400000));
      view.x = x - (sx - width / 2) / view.k; view.y = y + (sy - height / 2) / view.k;
      draw(); onView?.(view);
    }

    const position = event => { const r = overlay.getBoundingClientRect(); return [event.clientX - r.left, event.clientY - r.top]; };
    overlay.addEventListener('wheel', event => { event.preventDefault(); const [sx, sy] = position(event); zoom(Math.exp(-event.deltaY * 0.0015), sx, sy); }, {passive: false});
    overlay.addEventListener('pointerdown', event => {
      overlay.setPointerCapture(event.pointerId);
      const at = position(event);
      drag = {mode: tool, start: at, end: at, path: [at], view: {...view}, moved: false, shift: event.shiftKey};
    });
    overlay.addEventListener('pointermove', event => {
      const at = position(event);
      if (!drag) { const i = nearest(...at); onHover?.(i, at); return; }
      drag.end = at;
      if (Math.hypot(at[0] - drag.start[0], at[1] - drag.start[1]) > 4) drag.moved = true;
      if (drag.mode === 'pan') {
        view.x = drag.view.x - (at[0] - drag.start[0]) / view.k; view.y = drag.view.y + (at[1] - drag.start[1]) / view.k;
        onHover?.(-1, at); onView?.(view);
      } else if (drag.mode === 'lasso') drag.path.push(at);
      draw();
    });
    overlay.addEventListener('pointerup', event => {
      const current = drag; drag = null;
      if (!current) return;
      if (!current.moved) { onClick?.(nearest(...current.start), event); draw(); return; }
      if (current.mode === 'box') {
        const [x0, y0] = current.start, [x1, y1] = current.end;
        onSelect?.(within((sx, sy) => sx >= Math.min(x0, x1) && sx <= Math.max(x0, x1) && sy >= Math.min(y0, y1) && sy <= Math.max(y0, y1)), current.shift);
      } else if (current.mode === 'lasso' && current.path.length > 2) {
        onSelect?.(within((sx, sy) => inside(sx, sy, current.path)), current.shift);
      }
      draw();
    });
    overlay.addEventListener('pointerleave', () => { if (!drag) onHover?.(-1, [0, 0]); });
    overlay.addEventListener('dblclick', event => { const i = nearest(...position(event)); if (i >= 0) onOpen?.(i); });
    new ResizeObserver(resize).observe(container);
    resize();

    function png() {
      const out = document.createElement('canvas'); out.width = glCanvas.width; out.height = glCanvas.height;
      const c = out.getContext('2d'); c.fillStyle = '#fbfcfe'; c.fillRect(0, 0, out.width, out.height);
      for (const canvas of [densityCanvas, glCanvas, overlay]) c.drawImage(canvas, 0, 0);
      return new Promise(resolve => out.toBlob(resolve, 'image/png'));
    }

    return {
      setPoints, setStyle, fit, zoom, png, nearest, toScreen,
      setTool(name) { tool = name; container.classList.toggle('tool-box', name === 'box'); container.classList.toggle('tool-lasso', name === 'lasso'); },
      setLabels(value) { labels = value; draw(); },
      setDensity(weights, color) { densityWeights = weights; if (color) densityColor = color; draw(); },
      setFocus(i) { focus = i; draw(); },
      setRings(value) { rings = value; draw(); },
      center(i, k) { view = {x: xs[i], y: ys[i], k: Math.max(view.k, k || view.k)}; draw(); onView?.(view); },
      get view() { return {...view}; },
    };
  }
  return {create, inside};
})();
