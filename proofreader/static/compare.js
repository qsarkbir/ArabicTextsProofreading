'use strict';

const ORTHO = {'أ': 'ا', 'إ': 'ا', 'آ': 'ا', 'ٱ': 'ا', 'ى': 'ي', 'ی': 'ي', 'ئ': 'ي', 'ة': 'ه', 'ؤ': 'و', 'ک': 'ك', 'ء': ''};
function normWord(w, options = {}) {
  let s = w.replace(/[ـ‌-‏]/g, '');
  if (!options.vowels) s = s.replace(/[ؐ-ًؚ-ٰٟۖ-ۭ]/g, '');
  if (options.ortho) s = s.replace(/./g, c => ORTHO[c] ?? c);
  if (options.punct) s = s.replace(/[^\p{L}\p{M}\p{N}\[\]?]/gu, '');
  return s;
}
// Page search (openiti.matcher in Python): vowel signs, tatweel and the letter forms of ORTHO are ignored unless exact.
// A query with nothing left after that (a lone hamza or vowel sign) is searched as written
function searchMatcher(query, exact = false) {
  const fold = s => normWord(s, {ortho: true}), q = query.toLowerCase().trim(), folded = exact ? '' : fold(q).trim();
  return folded ? text => fold(text.toLowerCase()).includes(folded) : text => text.toLowerCase().includes(q);
}
// openiti.split cuts the text at every page marker, so a reading must never add one
const PAGE_MARK = /PageV\p{Nd}+P\p{Nd}+/gu;
const addsPageMark = (before, after) => (after.match(PAGE_MARK) || []).length > (before.match(PAGE_MARK) || []).length;
// words of the page text with their offsets; OpenITI markup is skipped so only the text is compared
function textTokens(text, options = {}) {
  const out = [];
  for (const m of text.matchAll(/\S+/g)) {
    let w = m[0], start = m.index;
    if (/^(\|EDITOR\||%~%|\$+|@)$/.test(w)) continue;
    const pre = w.match(/^(?:~~|#+|\|+)+/); // markup stuck to either end of a word (~~word, ~~~~word, word~~) is not part of it
    if (pre) { w = w.slice(pre[0].length); start += pre[0].length; }
    const post = w.match(/(?:~~)+$/);
    if (post) w = w.slice(0, -post[0].length);
    if (!w || /^(ms\d+|PageV\d+P\d+|@\w+|\|+|#+|=+)$/.test(w)) continue;
    const n = normWord(w, options);
    if (!n) continue;
    out.push({w, n, start, end: start + w.length});
  }
  return out;
}
// a page without words; the comparison settings do not matter, so that a leftover comma or hamza is never overlooked
const isBlankPage = text => !textTokens(text).length;
// the lines of a reading that belong to the text: the running header and the footnotes only when the settings include them
function ocrLines(ocrText, options = {}) {
  let lines = ocrText.split('\n');
  const fi = lines.findIndex(l => l.trim() === '@FOOTNOTES');
  if (fi >= 0) lines = options.foot ? lines.slice(0, fi).concat(lines.slice(fi + 1)) : lines.slice(0, fi);
  return lines.flatMap(l => {
    const head = l.match(/^\s*@HEADER(?![A-Za-z])/);
    return !head ? [l] : options.header ? [l.slice(head[0].length)] : [];
  });
}
function ocrTokens(ocrText, options = {}) {
  return ocrLines(ocrText, options).join('\n').split(/\s+/).filter(Boolean).map(w => ({w, n: normWord(w, options)})).filter(t => t.n);
}
// edit distance of two normalized words, 0 (same) .. 1 (nothing in common)
function wordDistance(x, y) {
  if (!x.length || !y.length) return 1;
  let prev = Array.from({length: y.length + 1}, (_, j) => j);
  for (let i = 1; i <= x.length; i++) {
    const cur = [i];
    for (let j = 1; j <= y.length; j++) cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x[i - 1] === y[j - 1] ? 0 : 1));
    prev = cur;
  }
  return prev[y.length] / Math.max(x.length, y.length);
}
// A run where the readings have different numbers of words (e.g. an extra word, or a run across a line break) is aligned
// word by word: words spelled alike become their own one-word blocks, so a line break or markup between them
// is never part of a replacement. Words without a close partner stay grouped.
const ALIGN_GAP = 0.5, ALIGN_CLOSE = 0.5, ALIGN_MAX = 80;
function alignBlock(A, B, [a1, a2, b1, b2]) {
  const n = a2 - a1, m = b2 - b1;
  if (!n || !m || n > ALIGN_MAX || m > ALIGN_MAX) return [[a1, a2, b1, b2]];
  const W = m + 1, cost = new Float64Array((n + 1) * W), D = (i, j) => wordDistance(A[a1 + i].n, B[b1 + j].n);
  for (let i = n; i >= 0; i--) for (let j = m; j >= 0; j--) {
    if (i === n && j === m) continue;
    let c = Infinity;
    if (i < n && j < m) c = D(i, j) + cost[(i + 1) * W + j + 1];
    if (i < n) c = Math.min(c, ALIGN_GAP + cost[(i + 1) * W + j]);
    if (j < m) c = Math.min(c, ALIGN_GAP + cost[i * W + j + 1]);
    cost[i * W + j] = c;
  }
  const out = [];
  let i = 0, j = 0, cur = null;
  const flush = () => { if (cur) { out.push(cur); cur = null; } };
  while (i < n || j < m) {
    const d = i < n && j < m ? D(i, j) : Infinity;
    if (d < Infinity && Math.abs(cost[i * W + j] - (d + cost[(i + 1) * W + j + 1])) < 1e-9) {
      if (d <= ALIGN_CLOSE) { flush(); out.push([a1 + i, a1 + i + 1, b1 + j, b1 + j + 1]); }
      else { cur = cur || [a1 + i, a1 + i, b1 + j, b1 + j]; cur[1] = a1 + i + 1; cur[3] = b1 + j + 1; }
      i++; j++;
    } else if (i < n && Math.abs(cost[i * W + j] - (ALIGN_GAP + cost[(i + 1) * W + j])) < 1e-9) {
      cur = cur || [a1 + i, a1 + i, b1 + j, b1 + j]; cur[1] = a1 + i + 1; i++;
    } else {
      cur = cur || [a1 + i, a1 + i, b1 + j, b1 + j]; cur[3] = b1 + j + 1; j++;
    }
  }
  flush();
  return out;
}
// word-level LCS; returns blocks [a1, a2, b1, b2] where the two readings differ
function diffBlocks(A, B, options = {}) {
  const n = A.length, m = B.length, W = m + 1;
  const L = new Uint16Array((n + 1) * W);
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
    L[i * W + j] = A[i].n === B[j].n ? L[(i + 1) * W + j + 1] + 1 : Math.max(L[(i + 1) * W + j], L[i * W + j + 1]);
  const blocks = [];
  let i = 0, j = 0, cur = null;
  const flush = () => { if (cur) { blocks.push(cur); cur = null; } };
  while (i < n || j < m) {
    if (i < n && j < m && A[i].n === B[j].n) { flush(); i++; j++; continue; }
    cur = cur || [i, i, j, j];
    if (j < m && (i === n || L[i * W + j + 1] >= L[(i + 1) * W + j])) { j++; cur[3] = j; }
    else { i++; cur[1] = i; }
  }
  flush();
  // split runs of equal length into one-word pairs so each gets its own button; pair the words of other runs by spelling
  return blocks.flatMap(([a1, a2, b1, b2]) => a2 - a1 === b2 - b1 && a2 > a1
    ? Array.from({length: a2 - a1}, (_, k) => [a1 + k, a1 + k + 1, b1 + k, b1 + k + 1]) : alignBlock(A, B, [a1, a2, b1, b2]))
    // words run together or split apart (امابعد / اما بعد) only differ in spacing
    .filter(([a1, a2, b1, b2]) => !options.space || A.slice(a1, a2).map(t => t.n).join('') !== B.slice(b1, b2).map(t => t.n).join(''));
}

// Where the words missing before token i go: right before that word (after markup stuck to it), or at the end of the last
// written line, so that the blank lines before the page marker stay behind the text. An EDITOR line takes no text: the words
// go on the line after it. An empty ~~ line is filled right after its ~~
function insertionPoint(text, A, i) {
  if (i < A.length) return A[i].start;
  const end = text.trimEnd().length;
  if (!end) return text.length;
  const last = text.slice(text.lastIndexOf('\n', end - 1) + 1, end);
  if (last.startsWith('### |EDITOR|')) return text.indexOf('\n', end) + 1 || text.length;
  if (/^(?:~~)+$/.test(last)) return end;
  return end + text.slice(end).match(/^[ \t]*/)[0].length;
}

// Do not infer absence from an incomplete reading or replace structural boundaries.
function readingPatch(text, A, B, block, truncated = false) {
  const [a1, a2, b1, b2] = block;
  const alt = B.slice(b1, b2).map(t => t.w).join(' ');
  if (truncated && a2 > a1) return null;
  if (/\[[?؟]\]/.test(alt)) return null; // [?] marks a word the AI could not read
  if (a1 === a2) {
    const at = insertionPoint(text, A, a1), left = text.slice(0, at), line = left.slice(left.lastIndexOf('\n') + 1);
    const out = a1 < A.length ? left + alt + ' ' + text.slice(at)
      : line.startsWith('### |EDITOR|') ? insertWords(left + '\n' + text.slice(at), at + 1, alt)
      : /^(?:~~)+$/.test(line) ? left + alt + text.slice(at)
      : insertWords(text, at, alt);
    return addsPageMark(text, out) ? null : out;
  }
  const start = A[a1].start;
  let end = A[a2 - 1].end;
  const span = text.slice(start, end);
  if (/[\r\n]/.test(span) || /%~%|~~|#|\||\bms\d+|PageV\d+P\d+/.test(span)) return null;
  for (let i = a1; i + 1 < a2; i++) {
    if (/[^\t ]/.test(text.slice(A[i].end, A[i + 1].start))) return null;
  }
  let from = start;
  if (!alt) { if (text[end] === ' ') end++; else if (text[start - 1] === ' ') from--; }
  const out = text.slice(0, from) + alt + text.slice(end);
  return addsPageMark(text, out) ? null : out;
}

// A page without any words takes the whole reading, one printed line per line: "# " starts a paragraph (the first line and
// after a blank line), "~~" continues it. Returns null when the page has words or the reading has nothing usable.
function fillFromReading(text, reading, options = {}) {
  if (!isBlankPage(text)) return null;
  const out = [];
  let start = true;
  for (const line of ocrLines(reading, options).map(l => l.trim())) {
    if (!line) { start = true; continue; }
    out.push((start ? '# ' : '~~') + line);
    start = false;
  }
  const body = out.join('\n');
  if (!body || addsPageMark('', body)) return null;
  const end = text.trimEnd().length, from = text.lastIndexOf('\n', end - 1) + 1;
  if (/^(#|~~)$/.test(text.slice(from, end).trim())) { // the empty paragraph of a new page is filled in place
    const rest = text.slice(end).replace(/^[ \t]+/, '');
    return text.slice(0, from) + body + (rest || '\n');
  }
  const head = end ? text.slice(0, end) + '\n' : '', rest = text.slice(end);
  return head + (end ? '' : rest.slice(0, rest.lastIndexOf('\n') + 1)) + body + '\n' + (end ? rest.replace(/^[ \t]*\r?\n/, '') : '');
}

if (typeof module !== 'undefined') {
  var {insertWords} = require('./core.js');
  module.exports = {normWord, searchMatcher, textTokens, isBlankPage, ocrTokens, diffBlocks, insertionPoint, readingPatch, fillFromReading};
}
