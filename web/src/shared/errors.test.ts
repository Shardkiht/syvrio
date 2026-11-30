import { describe, expect, it } from 'vitest';
import { ApiError, NetworkError } from '../api/client';
import { describeError, ErrorCode } from './errors';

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
});
