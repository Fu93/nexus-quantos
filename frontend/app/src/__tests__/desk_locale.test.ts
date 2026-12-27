import { describe, expect, it } from 'vitest';
import ts from 'typescript';
import '../../../terminal_locale.js';
import { readFileSync } from 'node:fs';

const html = readFileSync('../terminal.html', 'utf8');

type Translator = (literal: string | string[], ...values: string[]) => string;
const locale = (globalThis as typeof globalThis & {
  QuantosLocale: {
    resolve: (search: string, saved?: string) => string;
    translator: (lang: string) => Translator;
  }
}).QuantosLocale;
const en = locale.translator('en');
const zh = locale.translator('zh-TW');
const chinese = /[\u3400-\u9fff]/;
const doc = new DOMParser().parseFromString(html, 'text/html');

describe('standalone desk language contract', () => {
  it('honors a supported URL before the saved preference and keeps the direct-link default', () => {
    expect(locale.resolve('?lang=en-GB', 'zh-TW')).toBe('en');
    expect(locale.resolve('?lang=EN-US')).toBe('en');
    expect(locale.resolve('?lang=zh', 'en')).toBe('zh-TW');
    expect(locale.resolve('?lang=zh-TW', 'en')).toBe('zh-TW');
    expect(locale.resolve('?lang=fr', 'en')).toBe('en');
    expect(locale.resolve('')).toBe('zh-TW');
  });

  it('preserves whitespace and opaque values, including markup-like text and other placeholders', () => {
    expect(en('  走勢\n')).toBe('  Chart\n');
    expect(en('constructor')).toBe('constructor');
    const value = '原文 {1} <a> $&';
    expect(en(['[', '] ', ' 的 ', ' 面板未載入'], 'ERR', value, 'FA')).toBe(`[ERR] FA failed to load for ${value}`);
    expect(zh(['[', '] ', ' 的 ', ' 面板未載入'], 'ERR', value, 'FA')).toBe(`[ERR] ${value} 的 FA 面板未載入`);
    expect(en(value)).toBe(value);
  });

  it('keeps the unloaded valuation panel free of ratings and positive surprise claims', () => {
    for (const id of ['anrRatingBadge', 'anrSurpCategory', 'anrCoverageText']) {
      expect(doc.getElementById(id)?.textContent?.trim()).toBe('—');
    }
  });

  it('translates every Chinese label and accessibility attribute before data is rendered', () => {
    const missing = new Set<string>();
    function check(label: string | null) {
      if (label && chinese.test(label) && chinese.test(en(label))) missing.add(label.trim());
    }
    const walker = doc.createTreeWalker(doc, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      if (!node.parentElement?.closest('script, style, svg, [translate=no]')) check(node.textContent);
    }
    for (const attr of ['title', 'aria-label', 'placeholder', 'alt']) {
      doc.querySelectorAll(`[${attr}]`).forEach(el => check(el.getAttribute(attr)));
    }
    expect([...missing]).toEqual([]);
  });

  it('keeps every field exactly once in all dynamic translations, even with nested tags', () => {
    const missing = new Set<string>();
    let count = 0;
    function check(parts: string[]) {
      const tokens = parts.slice(1).map((_, i) => `⟦${i}⟧`);
      const value = en(parts, ...tokens);
      if (chinese.test(value) || value.includes('undefined') ||
          tokens.some(token => value.split(token).length !== 2)) {
        missing.add(parts.join('…'));
      }
      count++;
    }
    function inspect(node: ts.Node) {
      if (ts.isTaggedTemplateExpression(node) && ts.isIdentifier(node.tag) && node.tag.text === 'deskText') {
        const t = node.template;
        check(ts.isTemplateExpression(t) ? [t.head.text, ...t.templateSpans.map(s => s.literal.text)] : [t.text]);
      }
      if (ts.isCallExpression(node) && ts.isIdentifier(node.expression) && node.expression.text === 'deskText') {
        const value = node.arguments[0];
        if (ts.isStringLiteralLike(value)) check([value.text]);
      }
      ts.forEachChild(node, inspect);
    }
    doc.querySelectorAll('script:not([src])').forEach(script => {
      inspect(ts.createSourceFile('desk.js', script.textContent || '', ts.ScriptTarget.Latest, false, ts.ScriptKind.JS));
    });
    // Standalone desk scripts use paired language literals.
    // Include each label once and reject untranslated text outside these calls.
    function inspectPaired(node: ts.Node) {
      if (ts.isStringLiteralLike(node) && chinese.test(node.text)) {
        const call = node.parent;
        if (!ts.isCallExpression(call) || !ts.isIdentifier(call.expression) ||
            !['t', 'msg'].includes(call.expression.text) || call.arguments[0] !== node ||
            call.arguments.length !== 2 || !ts.isStringLiteralLike(call.arguments[1]) ||
            !call.arguments[1].text.trim() || chinese.test(call.arguments[1].text)) {
          missing.add(node.text);
        }
        count++;
      }
      ts.forEachChild(node, inspectPaired);
    }
    for (const file of ['terminal_risk.js', 'terminal_quality.js']) {
      inspectPaired(ts.createSourceFile(file, readFileSync('../' + file, 'utf8'), ts.ScriptTarget.Latest, true, ts.ScriptKind.JS));
    }
    expect(count).toBeGreaterThan(400);
    expect([...missing]).toEqual([]);
  });
});
