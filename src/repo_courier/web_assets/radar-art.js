/* 页面唯一的头条插画（矢量雷达）与线性图标集。
 * 几何来自 WEB-03 参考原型中的静态矢量图，随机数用固定种子，输出确定；
 * 只插入自家静态字符串，不接收任何外部内容。挂载为 window.RadarArt。 */
(function (root) {
  "use strict";

  function scene() {
    let seed = 93;
    const rnd = () => ((seed = (1664525 * seed + 1013904223) >>> 0) / 4294967296);
    const pi = Math.PI;
    void pi;

    function terrain(k, base, amp, color, trees) {
      let pts = "";
      let wood = "";
      for (let x = 0; x <= 706; x += 3) {
        const y = base + amp * (0.34 * Math.cos(x / 60 + k) + 0.32 * Math.sin(x / 47 + k)
          + 0.16 * Math.cos(x / 20 + k * 2) + 0.06 * Math.sin(x / 7)) + (rnd() - 0.5) * 4 - 0.04 * (x - 380);
        pts += x + "," + y.toFixed(1) + " ";
        if (trees && rnd() < 0.77) {
          const h = trees * (0.2 + rnd() * 0.9) * (1 + Math.abs(473 - x) / 160);
          wood += '<use href="#pine" transform="translate(' + x + " " + (y + 3) + ") scale(" + (h / 24).toFixed(2) + ')"/>';
        }
      }
      return '<g fill="' + color + '"><polygon points="' + pts + '705,300 0,300"/>' + wood + "</g>";
    }

    function dish(x, y, s, r) {
      let ribs = "";
      let grid = "";
      for (let a = -8; a <= 8; a += 1) {
        const t = a / 8;
        const xx = t * 110;
        const yy = Math.sqrt(1 - t * t) * 22;
        ribs += '<path d="M' + xx + " " + yy + " Q" + (xx * 0.76) + ' 62 0 63"/>';
        if (a % 2 === 0) grid += '<path d="M' + xx + " " + (-yy) + " V" + yy + '"/>';
      }
      for (let i = -3; i < 4; i += 1) {
        const l = Math.sqrt(1 - (i / 4) ** 2) * 110;
        grid += '<path d="M' + (-l) + " " + (i * 5.5) + "h" + l * 2 + '"/>';
      }
      return '<g transform="translate(' + x + " " + y + ") scale(" + s + ')" stroke="#124e48" fill="none" stroke-linejoin="round">'
        + '<g stroke-width="2.3"><path d="M-36 109 L-9 37 H7 L36 109 M-24 109L7 47M25 109L-8 47 M-30 100L18 69H-18L30 100Z"/><path stroke-width="5" d="M-43 111H44M0 40V104M-23 80H22"/><path fill="#276356" d="M-18 42V25h30v17zM-30 105h60v10h-60z"/></g>'
        + '<g transform="translate(0 32) rotate(' + r + ') translate(0 -65)"><path d="M-110 0 Q-76 69 0 67 Q76 69 110 0Z" fill="url(#bowl)" stroke-width="2"/><g stroke-width=".95">' + ribs + '</g><path d="M-99 17 Q0 91 99 17 M-86 32Q0 85 86 32 M-110 0Q0 94 110 0" stroke-width="1.4"/><ellipse rx="110" ry="22" fill="#c5e3d7" stroke-width="2.4"/><g stroke-width=".75" opacity=".66">' + grid + '</g><path d="M-86 14L0 -59L86 14M-40 20L0 -59L40 20M-9 -50H9" stroke-width="1.9"/><path d="M-4 -64H4V-54H-4Z" fill="#143e36"/><circle cy="-64" r="4.2" stroke="#f6fbdf" fill="#ff853e" stroke-width="1.5"/><path d="M-10 -68 Q0 -78 10 -68 M-15 -74 Q0 -89 15 -74" stroke-width="1.8" opacity=".8"/></g></g>';
    }

    let stars = "";
    let winds = "";
    for (let i = 0; i < 48; i += 1) {
      const x = 130 + 570 * rnd();
      const y = 8 + 150 * rnd();
      const s = rnd() * 2.6 + 1;
      stars += '<path stroke="' + (i % 6 ? "#fff" : "#97c5b1") + '" d="M' + x + " " + y + "h" + s * 2 + "m-" + s + " -" + s + "v" + s * 2 + '"/>';
    }
    for (let i = 0; i < 28; i += 1) {
      winds += '<rect x="' + (200 + rnd() * 480) + '" y="' + (104 + rnd() * 53) + '" height="1.2" width="' + (rnd() * 85 + 8) + '" rx="1" fill="white" opacity=".65"/>';
    }

    return '<svg class="scene" aria-hidden="true" viewBox="0 0 700 260" preserveAspectRatio="xMaxYMid slice" xmlns="http://www.w3.org/2000/svg">'
      + '<defs><linearGradient id="sky" x2="0" y2="1"><stop stop-color="#acdccc"/><stop offset=".64" stop-color="#f7f6cf"/><stop offset="1" stop-color="#c9e3c3"/></linearGradient>'
      + '<linearGradient id="bowl"><stop stop-color="#eff8e6"/><stop offset=".6" stop-color="#87bca7"/><stop offset="1" stop-color="#327766"/></linearGradient>'
      + '<linearGradient id="sun" x2="0" y2="1"><stop stop-color="#ffa76d"/><stop offset="1" stop-color="#ffd29d"/></linearGradient>'
      + '<pattern id="raster" width="4" height="4" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r=".66" fill="#335d55" opacity=".16"/></pattern>'
      + '<path id="pine" d="M0 0L-5 0 -2 -6 -4 -5 -1 -12 -3 -10 0 -24 3 -10 1 -12 4 -5 2 -6 5 0Z"/></defs>'
      + '<path fill="url(#sky)" d="M0 0h700v260H0z"/>'
      + '<g stroke="#fff" opacity=".77" fill="none"><path d="M170 142Q334 -48 696 38 M260 170Q523 -11 710 90" stroke-dasharray="4 5"/><circle cx="430" cy="225" r="212" opacity=".6"/><circle cx="430" cy="225" r="233" opacity=".5"/><circle cx="300" cy="55" r="3" fill="white"/></g>'
      + stars + '<circle cx="366" cy="118" r="62" fill="url(#sun)"/>' + winds
      + terrain(3.8, 170, 39, "#a3cbb7", 0) + terrain(2, 191, 52, "#78b3a2", 0) + terrain(1.2, 203, 32, "#509888", 5)
      + dish(288, 187, 0.42, 22) + terrain(0.6, 226, 25, "#2f7b6a", 6) + dish(508, 120, 1.02, -31)
      + terrain(4.9, 249, 20, "#175c50", 9) + terrain(5.5, 263, 18, "#0b4d42", 15)
      + '<rect width="700" height="260" fill="url(#raster)"/></svg>';
  }

  const paths = {
    search: '<circle cx="10" cy="10" r="6.5"/><path d="m15 15 6 6"/>',
    settings: '<path d="M10 3h4l.6 2.2 2 .9 2.2-1 2.1 3.5-1.7 1.7v3.4l1.7 1.7-2.1 3.5-2.2-1-2 .9L14 21h-4l-.6-2.2-2-.9-2.2 1-2.1-3.5 1.7-1.7v-3.4L3.1 8.6l2.1-3.5 2.2 1 2-.9z"/><circle cx="12" cy="12" r="3"/>',
    bookmark: "M6 3h12a1 1 0 0 1 1 1v17l-7-4-7 4V4a1 1 0 0 1 1-1z",
    external: "M10 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5M14 3h7v7m0-7L10 14",
    close: "M6 6l12 12M6 18 18 6",
    next: "M9 6l6 6-6 6",
    refresh: "M20 10a8 8 0 0 0-14-4L3 9m.5-6v6H9M4 14a8 8 0 0 0 14 4l3-3m-.5 6v-6H15",
    scan: '<path d="M8 3H4v4m12-4h4v4M8 21H4v-4m16 0v4h-4"/><circle cx="11" cy="11" r="4"/><path d="m14 14 3 3"/>',
    star: "M11 2 13.7 9 21 12 13.7 15 11 22 8 15 1 12 8 9zM19 2v5m-2.5-2.5h5",
    layers: "M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5",
    filter: '<path d="M3 7h4m4 0h10M3 17h10m4 0h4"/><circle cx="9" cy="7" r="2"/><circle cx="15" cy="17" r="2"/>',
    terminal: "M3 5l7 7-7 7M13 19h8",
    bubble: "M7 18H5a3 3 0 0 1-3-3V7a3 3 0 0 1 3-3h14a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3h-7l-5 4zM8 9h8m-8 4h5",
    wave: "M2 12h5l3-9 4 18 3-9h5",
    radio: '<circle cx="12" cy="12" r="2"/><path d="M8 7a6.5 6.5 0 0 0 0 10M16 7a6.5 6.5 0 0 1 0 10M5 4a10 10 0 0 0 0 16m14 0a10 10 0 0 0 0-16"/>',
    plus: "M12 4v16M4 12h16",
    tick: "M4 12l5 5L20 6",
    time: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    eye: '<path d="M2 12Q12 -3 22 12 12 27 2 12Z"/><circle cx="12" cy="12" r="3"/>',
    alert: '<path d="M12 3 2 20h20L12 3z"/><path d="M12 10v4m0 3v.5"/>',
    link: "M10 14a4 4 0 0 0 6 0l3-3a4 4 0 0 0-6-6l-1 1M14 10a4 4 0 0 0-6 0l-3 3a4 4 0 0 0 6 6l1-1",
  };

  function icon(name, size) {
    const body = paths[name] || "";
    const inner = body.startsWith("<") ? body : '<path d="' + body + '"/>';
    return '<svg aria-hidden="true" class="ic" width="' + (size || 18) + '" height="' + (size || 18) + '" viewBox="0 0 24 24">' + inner + "</svg>";
  }

  const brand = '<svg viewBox="0 0 40 40" fill="none" aria-hidden="true"><rect width="40" height="40" rx="12" fill="#08654f"/><g stroke="#eefff4" stroke-width="2.3" stroke-linecap="round"><path d="M32 19a12 12 0 1 1-11-11M26 21a6.5 6.5 0 1 1-7-7"/><path d="m20 20 9-9"/></g><circle cx="29" cy="11" r="3.3" fill="#c1f88d"/><circle cx="20" cy="20" r="2.6" fill="#fff"/></svg>';

  root.RadarArt = { brand, icon, scene };
})(typeof globalThis !== "undefined" ? globalThis : this);
