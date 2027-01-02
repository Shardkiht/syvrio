import { afterEach, describe, expect, it } from 'vitest';
import { ApiError, NetworkError } from '../api/client';
import { describeError, describeMessage, ErrorCode } from './errors';
import { setLanguage } from './i18n';

afterEach(() => setLanguage('en'));

describe('describeError', () => {
  it('keeps readable API errors unchanged', () => {
    const error = new ApiError('Memory changed.', ErrorCode.MEMORY_CHANGED, 409);
    expect(describeError(error)).toBe('Memory changed.');
  });

  it('uses one explicit message for transport failures', () => {
    expect(describeError(new NetworkError('socket details'))).toBe(
      'Network error. Check your connection and retry.',
    );
  });

  it('keeps readable local errors and hides empty or unknown values', () => {
    expect(describeError(new Error('Local validation failed.'))).toBe('Local validation failed.');
    expect(describeError(new Error(''))).toBe('Unknown error');
    expect(describeError({ message: 'untrusted object' })).toBe('Unknown error');
    expect(describeError(null)).toBe('Unknown error');
  });

  it('maps known error codes to fixed localized copy', () => {
    expect(describeError(new ApiError('Backend unavailable.', ErrorCode.BACKEND_UNAVAILABLE, 503)))
      .toBe('Could not reach the backend.');
    setLanguage('zh');
    expect(describeError(new ApiError('Backend unavailable.', ErrorCode.BACKEND_UNAVAILABLE, 503)))
      .toBe('无法连接到后端服务。');
  });

  it('falls back to known old English messages by category', () => {
    expect(describeError(
      new ApiError('Session is generating or has queued tasks; try again later.', undefined, 409),
    )).toBe('Session is generating or has queued tasks; try again later.');
    expect(describeError(new Error('litellm.RateLimitError: slow down')))
      .toBe('The provider rate-limited the last request.');
  });

  it('keeps unknown API codes and their readable messages', () => {
    expect(describeError(new ApiError('Some other failure.', 'some_other_code', 418)))
      .toBe('Some other failure.');
  });
});

describe('describeMessage', () => {
  it('maps known codes to fixed localized copy', () => {
    expect(describeMessage('Backend unavailable.', ErrorCode.BACKEND_UNAVAILABLE))
      .toBe('Could not reach the backend.');
  });

  it('falls back to known old English messages by category', () => {
    expect(describeMessage('litellm.RateLimitError: slow down'))
      .toBe('The provider rate-limited the last request.');
    expect(describeMessage('Session is generating or has queued tasks; try again later.'))
      .toBe('Session is generating or has queued tasks; try again later.');
  });

  it('keeps unknown messages and falls back to unknown for empty', () => {
    expect(describeMessage('Some other failure.', 'some_other_code')).toBe('Some other failure.');
    expect(describeMessage('')).toBe('Unknown error');
  });
});

describe('M17 backend error codes and receipts', () => {

  it('command_failed keeps the readable detail when present', () => {
    expect(describeMessage('Command failed: Missing the selected topic.', 'command_failed'))
      .toBe('Command failed: Missing the selected topic.');
    expect(describeMessage('Command failed (KeyError).', 'command_failed')).toBe('Command failed');
    expect(describeMessage('Command failed: Missing the selected topic.'))
      .toBe('Command failed: Missing the selected topic.');
  });


  it('maps LLM codes through describeError with ApiError params', () => {
    expect(describeError(new ApiError('raw', 'llm_missing_key', 400, { provider: 'openai' })))
      .toBe('The model provider needs an API key. Add it in Settings -> Providers.');
  });


  it('does not misclassify search_key_required or unknown specific codes via broad message patterns', () => {
    expect(describeError(new ApiError('tavily needs an API key.', ErrorCode.SEARCH_KEY_REQUIRED, 422)))
      .toBe('tavily needs an API key.');
    expect(describeError(new ApiError('The model request failed: empty response.', 'llm_empty_response', 502)))
      .toBe('The model request failed: empty response.');
    expect(describeMessage('tavily needs an API key.')).toBe('tavily needs an API key.');
    expect(describeMessage('The model provider needs an API key.')).toBe(
      'The model provider needs an API key. Add it in Settings -> Providers.',
    );

    setLanguage('zh');
    expect(describeError(new ApiError('tavily needs an API key.', ErrorCode.SEARCH_KEY_REQUIRED, 422)))
      .toBe('tavily needs an API key.');
    expect(describeMessage('The model returned an empty response.', 'llm_empty_response'))
      .toBe('The model returned an empty response.');
  });

  it('extracts legacy params for context_too_small and invalid_reasoning and never emits raw placeholders', () => {
    setLanguage('zh');
    expect(describeMessage('Context window must be at least 2,500 tokens.'))
      .toBe('上下文窗口至少为 2,500 tokens。');
    expect(describeMessage('Context window must be at least 4096 tokens.', ErrorCode.CONTEXT_TOO_SMALL))
      .toBe('上下文窗口至少为 4096 tokens。');
    expect(describeMessage('Allowed thinking options: low, high.'))
      .toBe('可用的思考档位：low, high。');
    expect(describeMessage('Allowed thinking options: minimal, max.', ErrorCode.INVALID_REASONING))
      .toBe('可用的思考档位：minimal, max。');

    // 无法提取数值/列表且缺少 params 时保留原文，绝不渲染 {min} / {allowed} 字面量。
    const unparseableMin = describeMessage('Context window must be at least the model minimum.');
    expect(unparseableMin).toBe('Context window must be at least the model minimum.');
    expect(unparseableMin).not.toContain('{min}');

    const missingMinCode = describeMessage('Window too small.', ErrorCode.CONTEXT_TOO_SMALL);
    expect(missingMinCode).toBe('Window too small.');
    expect(missingMinCode).not.toContain('{min}');

    const unparseableAllowed = describeMessage('Allowed thinking options are restricted.');
    expect(unparseableAllowed).toBe('Allowed thinking options are restricted.');
    expect(unparseableAllowed).not.toContain('{allowed}');

    const missingAllowedCode = describeMessage('Unsupported thinking mode.', ErrorCode.INVALID_REASONING);
    expect(missingAllowedCode).toBe('Unsupported thinking mode.');
    expect(missingAllowedCode).not.toContain('{allowed}');
  });
});
