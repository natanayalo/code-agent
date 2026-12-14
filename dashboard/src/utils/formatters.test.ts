import { describe, expect, it } from 'vitest';
import { formatLabel, isValidHttpUrl, summarizeTaskPrompt } from './formatters';

describe('formatters', () => {
  describe('formatLabel', () => {
    it('formats snake_case and kebab-case strings', () => {
      expect(formatLabel('shell_command')).toBe('Shell Command');
      expect(formatLabel('task-run-status')).toBe('Task Run Status');
    });

    it('preserves uppercase acronyms', () => {
      expect(formatLabel('CI_status')).toBe('CI Status');
      expect(formatLabel('PR_URL')).toBe('PR URL');
    });

    it('returns unknown for nullish or empty input', () => {
      expect(formatLabel(null)).toBe('unknown');
      expect(formatLabel(undefined)).toBe('unknown');
      expect(formatLabel('')).toBe('unknown');
    });
  });

  describe('isValidHttpUrl', () => {
    it('returns true for valid http and https URLs', () => {
      expect(isValidHttpUrl('http://localhost:3000')).toBe(true);
      expect(isValidHttpUrl('https://github.com/octocat/repo')).toBe(true);
    });

    it('returns false for non-http protocols', () => {
      expect(isValidHttpUrl('ftp://files.example.com')).toBe(false);
      expect(isValidHttpUrl('javascript:alert(1)')).toBe(false);
      expect(isValidHttpUrl('mailto:dev@example.com')).toBe(false);
    });

    it('returns false for invalid url strings and nullish values', () => {
      expect(isValidHttpUrl('not a valid url')).toBe(false);
      expect(isValidHttpUrl('')).toBe(false);
      expect(isValidHttpUrl(null)).toBe(false);
      expect(isValidHttpUrl(undefined)).toBe(false);
    });
  });

  describe('summarizeTaskPrompt', () => {
    it('returns empty summary and isTruncated=false for empty or whitespace input', () => {
      expect(summarizeTaskPrompt('')).toEqual({ summary: '', isTruncated: false });
      expect(summarizeTaskPrompt('   \n\t  ')).toEqual({ summary: '', isTruncated: false });
    });

    it('keeps short single-line prompts untruncated while stripping inline backticks', () => {
      expect(summarizeTaskPrompt('Fix `foo` bug in parser')).toEqual({
        summary: 'Fix foo bug in parser',
        isTruncated: false,
      });
    });

    it('strips markdown headings, list markers, and fenced code blocks and marks multiline prompts truncated', () => {
      const prompt = [
        '# Fix authentication bug',
        '- Check `session.ts`',
        '* Add tests',
        '```ts',
        'const valid = true;',
        '```',
      ].join('\n');

      expect(summarizeTaskPrompt(prompt)).toEqual({
        summary: 'Fix authentication bug Check session.ts Add tests const valid = true;',
        isTruncated: true,
      });
    });

    it('marks single-line prompts with fenced code blocks as truncated', () => {
      expect(summarizeTaskPrompt('Run ```npm test``` now')).toEqual({
        summary: 'Run npm test now',
        isTruncated: true,
      });
    });

    it('truncates long prompts cleanly at a word boundary and appends ellipsis', () => {
      const prompt = 'Investigate the intermittent dashboard layout overflow when rendering long prompts across narrow viewports';
      const result = summarizeTaskPrompt(prompt, 50);
      expect(result.isTruncated).toBe(true);
      expect(result.summary).toBe('Investigate the intermittent dashboard layout…');
      expect(result.summary.length).toBeLessThanOrEqual(51);
    });

    it('slices at maxChars when a single long token has no spaces', () => {
      const longToken = 'a'.repeat(40);
      expect(summarizeTaskPrompt(longToken, 15)).toEqual({
        summary: `${'a'.repeat(15)}…`,
        isTruncated: true,
      });
    });
  });
});
