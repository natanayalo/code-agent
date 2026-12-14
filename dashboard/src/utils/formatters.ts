/**
 * Converts snake_case or kebab-case strings into capitalized labels.
 * Example: "shell_command" -> "Shell Command"
 */
export const formatLabel = (value: string | undefined | null): string => {
  if (!value) return 'unknown';

  return value
    .split(/[_-]+/)
    .filter(Boolean)
    .map(word => {
      if (word.toUpperCase() === word) {
        return word;
      }
      return word.charAt(0).toUpperCase() + word.slice(1).toLowerCase();
    })
    .join(' ');
};

/**
 * Validates that a string is a safe HTTP or HTTPS URL.
 */
export const isValidHttpUrl = (url: string | null | undefined): boolean => {
  if (!url) return false;
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:';
  } catch {
    return false;
  }
};

export interface PromptSummaryResult {
  summary: string;
  isTruncated: boolean;
}

/**
 * Normalizes a potentially multiline or markdown-formatted task prompt into a
 * concise single-line summary and indicates whether the full prompt should be
 * offered behind an expand toggle.
 */
export const summarizeTaskPrompt = (
  rawText: string,
  maxChars = 120
): PromptSummaryResult => {
  const trimmedRaw = (rawText ?? '').trim();
  if (!trimmedRaw) {
    return { summary: '', isTruncated: false };
  }

  const hasMultipleLines = /\r?\n/.test(trimmedRaw);
  const hasFencedCode = trimmedRaw.includes('```');

  const cleanedLines = trimmedRaw
    .split(/\r?\n/)
    .map((line) => {
      const trimmed = line.trim();
      if (/^```/.test(trimmed)) {
        if (trimmed.length > 3 && trimmed.endsWith('```')) {
          return trimmed.slice(3, -3).trim();
        }
        return '';
      }
      return trimmed
        .replace(/^(?:#+\s+|[-*]\s+)/, '')
        .replace(/`([^`]*)`/g, '$1')
        .trim();
    })
    .filter(Boolean);

  const cleaned = cleanedLines.join(' ').replace(/\s+/g, ' ').trim();
  if (!cleaned) {
    return {
      summary: '',
      isTruncated: hasMultipleLines || hasFencedCode,
    };
  }

  const limit = Math.max(1, maxChars);
  if (cleaned.length <= limit) {
    return {
      summary: cleaned,
      isTruncated: hasMultipleLines || hasFencedCode,
    };
  }

  const candidate = cleaned.slice(0, limit);
  const nextChar = cleaned[limit] ?? '';
  const lastSpaceIndex = candidate.lastIndexOf(' ');
  const sliced =
    /\s/.test(nextChar) || lastSpaceIndex <= 0
      ? candidate.trimEnd()
      : candidate.slice(0, lastSpaceIndex).trimEnd();

  return {
    summary: `${sliced}…`,
    isTruncated: true,
  };
};
