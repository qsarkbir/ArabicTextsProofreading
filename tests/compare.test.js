'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {textTokens, isBlankPage, ocrTokens, diffBlocks, readingPatch, normWord, fillFromReading} = require('../proofreader/static/compare.js');
const options = {ortho:true, punct:true, space:true};
function changes(text, reading, truncated = false) {
  const A = textTokens(text, options), B = ocrTokens(reading, options);
  return diffBlocks(A, B, options).map(block => readingPatch(text, A, B, block, truncated));
}
test('OCR replacement cannot delete verse or paragraph structure', () => {
  assert.deepEqual(changes('غلط %~% خطأ سليم', 'صحيح سليم'), [null]);
  assert.deepEqual(changes('# غلط\n~~ خطأ\n# سليم', 'صحيح سليم'), [null]);
  assert.deepEqual(changes('wrong ms300 error end', 'right end'), [null]);
  assert.deepEqual(changes('wrong @PER01 error end', 'right end'), [null]);
});
test('incomplete readings cannot replace or delete original words', () => {
  assert.deepEqual(changes('alpha beta gamma', 'alpha', true), [null]);
  assert.deepEqual(changes('alpha beta', 'alpha gamma', true), [null]);
});
test('ordinary replacement and insertion still work', () => {
  assert.deepEqual(changes('alpha wrong end', 'alpha right end'), ['alpha right end']);
  assert.deepEqual(changes('alpha end', 'alpha beta end'), ['alpha beta end']);
});
test('vowel comparison is optional and never normalizes the source', () => {
  assert.equal(normWord('عَلَم', {}), normWord('علم', {}));
  assert.notEqual(normWord('عَلَم', {vowels:true}), normWord('علم', {vowels:true}));
  assert.notEqual(normWord('عَلَم،', {...options, vowels:true}), normWord('علم', {...options, vowels:true}));
  assert.equal(normWord('عَلَم،', {...options, vowels:true}), normWord('عَلَم', {...options, vowels:true}));
  assert.equal(textTokens('# عَلَم', {vowels:true})[0].w, 'عَلَم');
});
test('a run across a line break is split into word pairs, keeping the line break and markup', () => {
  const text = 'alphx zz!!\n~~# bravx charlx end', reading = 'alpha bravo charlie end';
  const A = textTokens(text, options), B = ocrTokens(reading, options);
  const blocks = diffBlocks(A, B, options);
  assert.deepEqual(blocks.map(([a1, a2, b1, b2]) => [A.slice(a1, a2).map(t => t.w).join(' '), B.slice(b1, b2).map(t => t.w).join(' ')]),
    [['alphx', 'alpha'], ['zz!!', ''], ['bravx', 'bravo'], ['charlx', 'charlie']]);
  let v = text;
  for (const block of blocks.slice().reverse()) v = readingPatch(v, A, B, block);
  assert.equal(v, 'alpha\n~~# bravo charlie end');
});
test('words without a close partner stay together, and a grouped run across a line still cannot be replaced', () => {
  assert.deepEqual(changes('alpha qqq www end', 'alpha xyz end'), ['alpha xyz end']);
  assert.deepEqual(changes('alpha qqq\n~~ www end', 'alpha xyz end'), [null]);
});
test('markup stuck to either end of a word is left alone when the word is replaced', () => {
  assert.deepEqual(changes('alpha\n~~wrongg~~\nend', 'alpha wrong end'), ['alpha\n~~wrong~~\nend']);
  assert.deepEqual(changes('alpha\n~~~~wrongg end', 'alpha wrong end'), ['alpha\n~~~~wrong end']);
  assert.deepEqual(changes('alpha #|wrongg end', 'alpha wrong end'), ['alpha #|wrong end']);
  assert.deepEqual(textTokens('~~~~ ~~ word~~~~', options).map(t => t.w), ['word']);
});
test('an inserted word keeps line markup attached and stays before the blank lines that end a page', () => {
  assert.deepEqual(changes('# alpha beta\n~~gamma end\n', 'alpha beta delta gamma end'), ['# alpha beta\n~~delta gamma end\n']);
  assert.deepEqual(changes('# alpha beta\n\n', 'alpha beta gamma'), ['# alpha beta gamma\n\n']);
  assert.deepEqual(changes('\n\n# \n', 'alpha beta'), ['\n\n# alpha beta\n']);
  assert.deepEqual(changes('', 'alpha'), ['alpha']);
  assert.deepEqual(changes('### |EDITOR|\n', 'alpha'), ['### |EDITOR|\nalpha']);
});
test('a word the AI could not read never replaces or enters the text', () => {
  assert.deepEqual(changes('alpha beta gamma', 'alpha [?] gamma'), [null]);
  assert.deepEqual(changes('alpha gamma', 'alpha [?] gamma'), [null]);
});
test('an empty page takes the whole reading with its line breaks', () => {
  const reading = '@HEADER 12\nalpha beta\ngamma [?]\n\ndelta\n@FOOTNOTES\n(1) note';
  const body = '# alpha beta\n~~gamma [?]\n# delta';
  assert.equal(fillFromReading('\n\n# \n', reading), `\n\n${body}\n`); // a page made from a PDF
  assert.equal(fillFromReading('', reading), `${body}\n`);
  assert.equal(fillFromReading('\n\n', reading), `\n\n${body}\n`);
  assert.equal(fillFromReading('\n### |EDITOR|\n\n', reading), `\n### |EDITOR|\n${body}\n\n`);
  assert.equal(fillFromReading('# ', reading, {header:true, foot:true}), '# 12\n~~alpha beta\n~~gamma [?]\n# delta\n~~(1) note\n');
  const text = fillFromReading('# \n', reading);
  assert.deepEqual(diffBlocks(textTokens(text, options), ocrTokens(reading, options), options), []);
});
test('a reading is never poured into a page that has words, nor one that would split the page', () => {
  assert.equal(fillFromReading('# alpha\n', 'beta'), null);
  assert.equal(fillFromReading('# \n', '@HEADER 12'), null);
  assert.equal(fillFromReading('# \n', 'alpha PageV01P002 beta'), null);
});
test('a reading never adds a page marker, whether inserted, replacing a word or filling a page', () => {
  assert.deepEqual(changes('# alpha', 'alpha PageV01P002'), [null]);
  assert.deepEqual(changes('# alpha beta', 'PageV01P002 alpha beta'), [null]);
  assert.deepEqual(changes('# alpha beta', 'alpha PageV٠١P٠٠٢'), [null]);
  assert.deepEqual(changes('# alpha', 'alpha xPageV01P002.'), [null]);
  assert.deepEqual(changes('alpha PageV01P001', 'alpha beta'), ['alpha PageV01P001 beta']); // a marker the user typed does not block other words
});

test('words added at the end respect an empty ~~ line and an EDITOR line', () => {
  assert.deepEqual(changes('# alpha\n~~', 'alpha beta'), ['# alpha\n~~beta']);
  assert.deepEqual(changes('# alpha\n~~ \n\n', 'alpha beta'), ['# alpha\n~~beta \n\n']);
  assert.deepEqual(changes('# alpha ~~\n', 'alpha beta'), ['# alpha ~~ beta\n']);
  assert.deepEqual(changes('# alpha\n#\n', 'alpha beta'), ['# alpha\n# beta\n']);
  assert.deepEqual(changes('# alpha\n### |EDITOR|', 'alpha beta'), ['# alpha\n### |EDITOR|\nbeta']);
  assert.deepEqual(changes('# alpha\n### |EDITOR| ', 'alpha beta'), ['# alpha\n### |EDITOR| \nbeta']);
  assert.deepEqual(changes('# alpha\n### |EDITOR|\n\n', 'alpha beta'), ['# alpha\n### |EDITOR|\nbeta\n']);
});

test('an indented @HEADER line is still the running header', () => {
  for (const head of ['  @HEADER 123', '\t@HEADER 123', '@HEADER: 123', '@HEADER١٢٣', '@HEADER']) {
    assert.equal(fillFromReading('# \n', `${head}\nalpha`), '# alpha\n', head);
    assert.deepEqual(ocrTokens(`${head}\nalpha`).map(t => t.w), ['alpha'], head);
  }
  assert.deepEqual(ocrTokens('  @HEADER 123\nalpha', {header: true}).map(t => t.w), ['123', 'alpha']);
});

test('whether a page is blank does not depend on the comparison settings', () => {
  for (const text of ['', '# \n', '~~\n\n', '### |EDITOR|\n']) assert.equal(isBlankPage(text), true, text);
  for (const text of ['# ،', '# ء', '# alpha']) {
    assert.equal(isBlankPage(text), false, text);
    assert.equal(fillFromReading(text, 'beta', {ortho: true, punct: true}), null, text);
  }
  assert.deepEqual(changes('# ،', 'alpha beta'), ['# ، alpha beta']);
});

test('page search follows the cases shared with Python', () => {
  const {searchMatcher} = require('../proofreader/static/compare.js');
  for (const c of require('./fixtures/search/cases.json')) {
    assert.equal(searchMatcher(c.q)(c.text), c.loose, `loose ${JSON.stringify(c)}`);
    assert.equal(searchMatcher(c.q, true)(c.text), c.exact, `exact ${JSON.stringify(c)}`);
  }
});
