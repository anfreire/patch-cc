"""Runtime code of ``sixel-images``: Claude's kitty pictures drawn as sixel.

Claude Code draws a picture as a kitty graphics upload plus placeholder
characters in its ordinary text. This block answers the two queries that decide
whether it does, keeps the uploads, and replaces each run of placeholders on its
way to the terminal with a sixel strip one line high.
"""

from __future__ import annotations

SIXEL_BLOCK = r"""
  // -- Kitty pictures as sixel (Windows Terminal)
  if (_isInteractive && process.env.WT_SESSION && !process.env.TMUX) {
    process.env.PATCH_CC_SIXEL = "1";

    // Windows Terminal lays sixel out on cells of this size, whatever the font.
    const CELL_W = 10, CELL_H = 20;
    const CLEAR = 255;
    // Kitty's row/column marks: the n-th combining character stands for n.
    const _markOrder = new Map((
    "305 30D 30E 310 312 33D 33E 33F 346 34A 34B 34C 350 351 352 357 35B 363 364 " +
    "365 366 367 368 369 36A 36B 36C 36D 36E 36F 483 484 485 486 487 592 593 594 " +
    "595 597 598 599 59C 59D 59E 59F 5A0 5A1 5A8 5A9 5AB 5AC 5AF 5C4 610 611 612 " +
    "613 614 615 616 617 657 658 659 65A 65B 65D 65E 6D6 6D7 6D8 6D9 6DA 6DB 6DC " +
    "6DF 6E0 6E1 6E2 6E4 6E7 6E8 6EB 6EC 730 732 733 735 736 73A 73D 73F 740 741 " +
    "743 745 747 749 74A 7EB 7EC 7ED 7EE 7EF 7F0 7F1 7F3 816 817 818 819 81B 81C " +
    "81D 81E 81F 820 821 822 823 825 826 827 829 82A 82B 82C 82D 951 953 954 F82 " +
    "F83 F86 F87 135D 135E 135F 17DD 193A 1A17 1A75 1A76 1A77 1A78 1A79 1A7A 1A7B " +
    "1A7C 1B6B 1B6D 1B6E 1B6F 1B70 1B71 1B72 1B73 1CD0 1CD1 1CD2 1CDA 1CDB 1CE0 " +
    "1DC0 1DC1 1DC3 1DC4 1DC5 1DC6 1DC7 1DC8 1DC9 1DCB 1DCC 1DD1 1DD2 1DD3 1DD4 " +
    "1DD5 1DD6 1DD7 1DD8 1DD9 1DDA 1DDB 1DDC 1DDD 1DDE 1DDF 1DE0 1DE1 1DE2 1DE3 " +
    "1DE4 1DE5 1DE6 1DFE 20D0 20D1 20D4 20D5 20D6 20D7 20DB 20DC 20E1 20E7 20E9 " +
    "20F0 2CEF 2CF0 2CF1 2DE0 2DE1 2DE2 2DE3 2DE4 2DE5 2DE6 2DE7 2DE8 2DE9 2DEA " +
    "2DEB 2DEC 2DED 2DEE 2DEF 2DF0 2DF1 2DF2 2DF3 2DF4 2DF5 2DF6 2DF7 2DF8 2DF9 " +
    "2DFA 2DFB 2DFC 2DFD 2DFE 2DFF A66F A67C A67D A6F0 A6F1 A8E0 A8E1 A8E2 A8E3 " +
    "A8E4 A8E5 A8E6 A8E7 A8E8 A8E9 A8EA A8EB A8EC A8ED A8EE A8EF A8F0 A8F1 AAB0 " +
    "AAB2 AAB3 AAB7 AAB8 AABE AABF AAC1 FE20 FE21 FE22 FE23 FE24 FE25 FE26 10A0F " +
    "10A38 1D185 1D186 1D187 1D188 1D189 1D1AA 1D1AB 1D1AC 1D1AD 1D242 1D243 " +
    "1D244"
    ).split(" ").map((hex, n) => [String.fromCodePoint(parseInt(hex, 16)), n]));

    function _decodePng(png) {
      let width, height, depth, type, interlace, colors, alphas;
      const data = [];
      for (let at = 8; at < png.length;) {
        const size = png.readUInt32BE(at);
        const kind = png.toString("latin1", at + 4, at + 8);
        const body = png.subarray(at + 8, at + 8 + size);
        if (kind === "IHDR") {
          width = body.readUInt32BE(0);
          height = body.readUInt32BE(4);
          [depth, type, , , interlace] = body.subarray(8);
        } else if (kind === "PLTE") colors = body;
        else if (kind === "tRNS") alphas = body;
        else if (kind === "IDAT") data.push(body);
        at += size + 12;
      }
      const channels = { 0: 1, 2: 3, 3: 1, 4: 2, 6: 4 }[type];
      if (depth !== 8 || interlace || !channels) throw new Error("unsupported PNG");

      const raw = _builtin("zlib").inflateSync(Buffer.concat(data));
      const stride = width * channels;
      const px = new Uint8Array(stride * height);
      for (let y = 0; y < height; y++) {
        const from = y * (stride + 1) + 1, to = y * stride;
        const filter = raw[from - 1];
        for (let x = 0; x < stride; x++) {
          const left = x >= channels ? px[to + x - channels] : 0;
          const up = y ? px[to + x - stride] : 0;
          let guess = 0;
          if (filter === 1) guess = left;
          else if (filter === 2) guess = up;
          else if (filter === 3) guess = (left + up) >> 1;
          else if (filter === 4) {
            const corner = x >= channels && y ? px[to + x - stride - channels] : 0;
            const dLeft = Math.abs(up - corner), dUp = Math.abs(left - corner);
            const dCorner = Math.abs(left + up - 2 * corner);
            guess = dLeft <= dUp && dLeft <= dCorner ? left : dUp <= dCorner ? up : corner;
          }
          px[to + x] = raw[from + x] + guess;
        }
      }

      const rgba = new Uint8Array(width * height * 4);
      for (let i = 0, at = 0; i < rgba.length; i += 4, at += channels) {
        if (type === 3) {
          rgba.set(colors.subarray(px[at] * 3, px[at] * 3 + 3), i);
          rgba[i + 3] = alphas?.[px[at]] ?? 255;
        } else {
          const step = channels < 3 ? 0 : 1;
          rgba[i] = px[at];
          rgba[i + 1] = px[at + step];
          rgba[i + 2] = px[at + 2 * step];
          rgba[i + 3] = channels === 2 || channels === 4 ? px[at + channels - 1] : 255;
        }
      }
      return { width, height, rgba };
    }

    // Averages the source pixels under each target pixel, weighted by alpha.
    function _resample({ width, height, rgba }, toWidth, toHeight) {
      const out = new Uint8Array(toWidth * toHeight * 4);
      const edges = (from, to) => Array.from({ length: to }, (_, i) => {
        const start = Math.floor(i * from / to);
        return [start, Math.max(start + 1, Math.ceil((i + 1) * from / to))];
      });
      const columns = edges(width, toWidth), rows = edges(height, toHeight);
      let to = 0;
      for (const [top, bottom] of rows) for (const [left, right] of columns) {
        let r = 0, g = 0, b = 0, a = 0;
        for (let y = top; y < bottom; y++) {
          for (let at = (y * width + left) * 4, end = (y * width + right) * 4; at < end; at += 4) {
            const alpha = rgba[at + 3];
            r += rgba[at] * alpha;
            g += rgba[at + 1] * alpha;
            b += rgba[at + 2] * alpha;
            a += alpha;
          }
        }
        if (a) { out[to] = r / a; out[to + 1] = g / a; out[to + 2] = b / a; }
        out[to + 3] = a / ((bottom - top) * (right - left));
        to += 4;
      }
      return out;
    }

    // Median cut over 15-bit colors to 255 registers; CLEAR marks transparent pixels.
    function _quantize(rgba) {
      const pixels = new Uint8Array(rgba.length / 4).fill(CLEAR);
      const shades = new Uint16Array(pixels.length);
      const uses = new Uint32Array(1 << 15);
      for (let i = 0, at = 0; i < pixels.length; i++, at += 4) {
        shades[i] = (rgba[at] >> 3) << 10 | (rgba[at + 1] >> 3) << 5 | rgba[at + 2] >> 3;
        if (rgba[at + 3] > 127) uses[shades[i]]++;
      }
      const part = (shade, channel) => shade >> (10 - channel * 5) & 31;
      const group = (members) => {
        let total = 0, spread = 0, channel = 0;
        for (const shade of members) total += uses[shade];
        for (let c = 0; c < 3; c++) {
          let low = 31, high = 0;
          for (const shade of members) {
            low = Math.min(low, part(shade, c));
            high = Math.max(high, part(shade, c));
          }
          if (high - low > spread) { spread = high - low; channel = c; }
        }
        return { members, total, channel, rank: spread * Math.sqrt(total) };
      };
      const groups = [group([...uses.keys()].filter((shade) => uses[shade]))];
      while (groups.length < CLEAR) {
        const widest = groups.reduce((a, b) => (b.rank > a.rank ? b : a));
        if (!widest.rank) break;
        const { members, total, channel } = widest;
        members.sort((a, b) => part(a, channel) - part(b, channel));
        let cut = 0;
        for (let seen = 0; cut < members.length - 1 && seen < total / 2; cut++) seen += uses[members[cut]];
        groups.splice(groups.indexOf(widest), 1, group(members.slice(0, cut)), group(members.slice(cut)));
      }
      const registerOf = new Uint8Array(1 << 15);
      const registers = groups.map(({ members, total }, register) => [0, 1, 2].map((channel) => {
        let sum = 0;
        for (const shade of members) {
          registerOf[shade] = register;
          sum += part(shade, channel) * uses[shade];
        }
        return Math.round(sum / (total || 1) / 31 * 100);
      }).join(";"));
      for (let i = 0; i < pixels.length; i++) if (rgba[i * 4 + 3] > 127) pixels[i] = registerOf[shades[i]];
      return { pixels, registers };
    }

    // One line of cells as a sixel picture of its own, so it moves as text does.
    function _encodeStrip({ pixels, registers, columns }, row, column, cells) {
      const width = cells * CELL_W;
      const used = new Set(), bands = [];
      for (let y = 0; y < CELL_H; y += 6) {
        const planes = new Map();
        for (let dy = 0; dy < Math.min(6, CELL_H - y); dy++) {
          const start = (row * CELL_H + y + dy) * columns * CELL_W + column * CELL_W;
          for (let x = 0; x < width; x++) {
            const register = pixels[start + x];
            if (register === CLEAR) continue;
            let plane = planes.get(register);
            if (!plane) planes.set(register, plane = new Uint8Array(width));
            plane[x] |= 1 << dy;
          }
        }
        bands.push([...planes].map(([register, plane]) => {
          used.add(register);
          let line = "#" + register;
          for (let x = 0, end; x < width; x = end) {
            for (end = x + 1; end < width && plane[end] === plane[x];) end++;
            const dots = String.fromCharCode(63 + plane[x]);
            if (end < width || plane[x]) line += end - x > 3 ? "!" + (end - x) + dots : dots.repeat(end - x);
          }
          return line;
        }).join("$"));
      }
      const palette = [...used].map((register) => "#" + register + ";2;" + registers[register]).join("");
      return "\x1bP0;1;0q\"1;1;" + width + ";" + CELL_H + palette + bands.join("-") + "\x1b\\";
    }

    const _pictures = new Map();
    let _upload = null;
    let _color = 0;

    function _place(picture, columns, rows) {
      if (!picture || !columns || !rows || (picture.columns === columns && picture.rows === rows)) return;
      const rgba = _resample(picture.source, columns * CELL_W, rows * CELL_H);
      Object.assign(picture, { columns, rows, strips: new Map() }, _quantize(rgba));
    }

    function _graphicsCommand(control, payload) {
      const keys = Object.fromEntries(control.split(",").map((pair) => pair.split("=")));
      if (keys.a === "T" || keys.a === "t") _upload = { keys, payload: "" };
      if (_upload && (keys.a === undefined || keys.a === _upload.keys.a)) {
        _upload.payload += payload;
        if (keys.m === "1") return;
        const { i, c, r, f, s, v } = _upload.keys;
        const bytes = Buffer.from(_upload.payload, "base64");
        _upload = null;
        _pictures.delete(i);
        try {
          const source = f === "100" ? _decodePng(bytes) : { width: +s, height: +v, rgba: bytes };
          const picture = { source };
          _place(picture, +c, +r);
          _pictures.set(i, picture);
        } catch {}
      } else if (keys.a === "p") _place(_pictures.get(keys.i), +keys.c, +keys.r);
      else if (keys.a === "d" && keys.d === "I") _pictures.delete(keys.i);
    }

    function _drawPlaceholders(run) {
      const cells = [...run.matchAll(/\u{10EEEE}(\p{M}*)/gu)].map(([, marks]) =>
        [...marks].map((mark) => _markOrder.get(mark)));
      let [row, column, high] = cells[0];
      const picture = _pictures.get(String((high ?? 0) * 2 ** 24 + _color));
      if (!picture?.strips) return " ".repeat(cells.length);
      let out = "";
      for (let at = 0, end; at < cells.length; at = end) {
        [row = row, column = column] = cells[at];
        const isNext = ([r = row, c = column + end - at]) => r === row && c === column + end - at;
        for (end = at + 1; end < cells.length && isNext(cells[end]);) end++;
        const size = end - at, key = row + ";" + column + ";" + size;
        if (!picture.strips.has(key)) picture.strips.set(key, _encodeStrip(picture, row, column, size));
        out += "\x1b7" + " ".repeat(size) + "\x1b8" + picture.strips.get(key) + "\x1b8\x1b[" + size + "C";
        column += size;
      }
      return out;
    }

    const _graphics = /\x1b_G([^;\x1b]*)(?:;([^\x1b]*))?\x1b\\|\x1b\[([\d;:]*)m|((?:\u{10EEEE}\p{M}*)+)/gu;
    const _foreground = /(?:^|;)38[;:](?:5[;:](\d+)|2[;:](\d+)[;:](\d+)[;:](\d+))/;
    function _toSixel(frame) {
      return frame.replace(_graphics, (match, control, payload = "", style, run) => {
        if (control !== undefined) { _graphicsCommand(control, payload); return ""; }
        if (run) return _drawPlaceholders(run);
        const color = _foreground.exec(style);
        if (color) _color = color[1] ? +color[1] : +color[2] << 16 | +color[3] << 8 | +color[4];
        return match;
      });
    }

    // Answers the terminal-name and picture queries as kitty does.
    function _answerQueries(frame) {
      let answers = "";
      const rest = frame
        .replace("\x1b[>0q", () => { answers += "\x1bP>|kitty(0.40.0)\x1b\\"; return ""; })
        .replace(/\x1b_G([^;\x1b]*\ba=q\b[^;\x1b]*);[^\x1b]*\x1b\\/g, (_, control) => {
          if (/\bt=d\b/.test(control)) answers += "\x1b_G" + /\bi=\d+/.exec(control)[0] + ";OK\x1b\\";
          return "";
        });
      if (answers) process.stdin.unshift(Buffer.from(answers, "latin1"));
      return rest;
    }

    // Claude Code replaces stdout.write at startup: the setter keeps us in front.
    let _write = process.stdout.write;
    const _writeSixel = function(chunk, ...rest) {
      if (typeof chunk === "string" && /\x1b_G|\x1b\[>0q|\u{10EEEE}/u.test(chunk)) chunk = _toSixel(_answerQueries(chunk));
      return _write.call(this, chunk, ...rest);
    };
    Object.defineProperty(process.stdout, "write", {
      configurable: true,
      enumerable: true,
      get: () => _writeSixel,
      set: (write) => { if (write !== _writeSixel) _write = write; },
    });
  }
"""
