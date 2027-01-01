import { describe, expect, it } from 'vitest'
import {
  isConfirmedCancelReceipt,
  parseDefinitivePlaceError,
  parsePlaceResult,
  receiptFailureReason
} from './order-receipts'

describe('parseDefinitivePlaceError', () => {
  it('extracts reason from Error or string with the definitive rejection prefix', () => {
    expect(parseDefinitivePlaceError(new Error('Order rejected by exchange: insufficient margin'))).toBe(
      'insufficient margin'
    )
    expect(parseDefinitivePlaceError('Order rejected by exchange:   bad price  ')).toBe('bad price')
    expect(parseDefinitivePlaceError('Order rejected by exchange:   ')).toBe('Order rejected by exchange')
  })

  it('returns null for non-matching or non-string errors', () => {
    expect(parseDefinitivePlaceError(new Error('ECONNRESET'))).toBeNull()
    expect(parseDefinitivePlaceError({ message: 'Order rejected by exchange: x' })).toBeNull()
    expect(parseDefinitivePlaceError(null)).toBeNull()
  })
})

describe('receiptFailureReason', () => {
  it('prefers non-empty error, then reason, then status, then fallback', () => {
    expect(receiptFailureReason({ error: 'bad qty', reason: 'ignored', status: 'rejected' }, 'fb')).toBe('bad qty')
    expect(receiptFailureReason({ error: '   ', reason: 'risk block' }, 'fb')).toBe('risk block')
    expect(receiptFailureReason({ status: 'failed' }, 'fb')).toBe('fb (status: failed)')
    expect(receiptFailureReason({ status: '' }, 'fb')).toBe('fb')
    expect(receiptFailureReason(null, 'fb')).toBe('fb')
  })
})

describe('isConfirmedCancelReceipt', () => {
  it('accepts cancelled status or boolean cancelled with matching orderId and no error', () => {
    expect(isConfirmedCancelReceipt({ orderId: 'O1', status: 'cancelled' }, 'O1')).toBe(true)
    expect(isConfirmedCancelReceipt({ orderId: 'O1', status: 'canceled', ok: true, success: true }, 'O1')).toBe(true)
    expect(isConfirmedCancelReceipt({ orderId: 'O1', cancelled: true, error: false }, 'O1')).toBe(true)
  })

  it('rejects mismatched ids, negative flags, errors, and non-cancelled statuses', () => {
    expect(isConfirmedCancelReceipt({ orderId: 'O2', status: 'cancelled' }, 'O1')).toBe(false)
    expect(isConfirmedCancelReceipt({ orderId: 'O1', status: 'cancelled', ok: false }, 'O1')).toBe(false)
    expect(isConfirmedCancelReceipt({ orderId: 'O1', status: 'cancelled', success: false }, 'O1')).toBe(false)
    expect(isConfirmedCancelReceipt({ orderId: 'O1', status: 'cancelled', cancelled: false }, 'O1')).toBe(false)
    expect(isConfirmedCancelReceipt({ orderId: 'O1', status: 'cancelled', error: true }, 'O1')).toBe(false)
    expect(isConfirmedCancelReceipt({ orderId: 'O1', status: 'open', cancelled: true }, 'O1')).toBe(false)
    expect(isConfirmedCancelReceipt([], 'O1')).toBe(false)
  })
})

describe('parsePlaceResult', () => {
  it('returns ok for consistent positive receipts', () => {
    expect(parsePlaceResult({ orderId: 'O1', status: 'open', ok: true, success: true, error: false })).toEqual({
      kind: 'ok',
      orderId: 'O1',
      status: 'open'
    })
    expect(parsePlaceResult({ orderId: 'O2' })).toEqual({
      kind: 'ok',
      orderId: 'O2',
      status: undefined
    })
    expect(parsePlaceResult({ orderId: 'O3', status: undefined })).toEqual({
      kind: 'ok',
      orderId: 'O3',
      status: undefined
    })
    expect(parsePlaceResult({ orderId: 'O4', status: 'open', rejected: false })).toEqual({
      kind: 'ok',
      orderId: 'O4',
      status: 'open'
    })
  })

  it.each([
    ['status:rejected alone', { status: 'rejected' }, 'Order rejected by exchange (status: rejected)'],
    ['status:rejected with success:false and error', { success: false, status: 'rejected', error: 'denied' }, 'denied'],
    ['status:rejected with ok:false and success:false', { ok: false, success: false, status: 'rejected' }, 'Order rejected by exchange (status: rejected)'],
    ['status:rejected with ok:false and zero filled', { ok: false, status: 'rejected', filled: 0, reason: 'min size' }, 'min size'],
    ['status:rejected with -0 filled', { status: 'rejected', filled: -0 }, 'Order rejected by exchange (status: rejected)'],
    ['rejected:true alone', { rejected: true }, 'Order rejected by exchange'],
    ['rejected:true with success:false and reason', { success: false, rejected: true, reason: 'insufficient funds' }, 'insufficient funds'],
    ['rejected:true with ok:false and zero filled', { ok: false, rejected: true, filled: 0, reason: 'marginExceeded' }, 'marginExceeded']
  ])('returns rejected for definitive rejection (%s)', (_label, receipt, expectedError) => {
    expect(parsePlaceResult(receipt)).toEqual({ kind: 'rejected', error: expectedError })
  })

  it.each([
    ['non-object', null],
    ['array', ['O1']],
    ['missing orderId', { status: 'open' }],
    ['empty orderId', { orderId: '', status: 'open' }],
    ['non-string orderId', { orderId: 123, status: 'open' }],
    ['success:false with timeout error', { success: false, error: 'timeout' }],
    ['ok:false with timeout error', { ok: false, error: 'timed out waiting for venue acknowledgement' }],
    ['status:failed with timeout error', { status: 'failed', error: 'timeout' }],
    ['status:failed with ok:false, success:false, and timeout error', { ok: false, success: false, status: 'failed', error: 'timeout' }],
    ['status:failed with ok:false and success:false without rejection evidence', { ok: false, success: false, status: 'failed' }],
    ['status:failed alone', { status: 'failed' }],
    ['success:false with generic error without rejection evidence', { success: false, error: 'denied' }],
    ['ok:false with reason without rejection evidence', { ok: false, reason: 'bad' }],
    ['ok:false with undefined status and zero filled without rejection evidence', { ok: false, status: undefined, filled: 0, reason: 'min size' }],
    ['ok:false and success:false without rejection evidence', { ok: false, success: false }],
    ['status:error is negative but not definitive rejection', { orderId: 'O1', status: 'error' }],
    ['non-string status', { orderId: 'O1', status: 42 }],
    ['non-boolean ok', { orderId: 'O1', ok: 'yes' }],
    ['non-boolean success', { orderId: 'O1', success: 1 }],
    ['ok:false with status:open', { ok: false, status: 'open' }],
    ['ok:false with status:error', { ok: false, status: 'error' }],
    ['ok:false with non-string status', { ok: false, status: 5 }],
    ['ok:false with success:true', { ok: false, success: true }],
    ['success:false with ok:true', { success: false, ok: true }],
    ['status:rejected with ok:true', { status: 'rejected', ok: true }],
    ['status:rejected with success:true', { status: 'rejected', success: true }],
    ['status:rejected with rejected:false', { status: 'rejected', rejected: false }],
    ['rejected:true with status:open', { orderId: 'O1', status: 'open', rejected: true }],
    ['rejected:true with ok:true', { rejected: true, ok: true }],
    ['rejected:true with success:true', { rejected: true, success: true }],
    ['rejected:true with positive filled', { rejected: true, filled: 0.5 }],
    ['rejected:true with undefined filled', { rejected: true, filled: undefined }],
    ['non-boolean rejected on open receipt', { orderId: 'O1', status: 'open', rejected: 'yes' }],
    ['undefined rejected on open receipt', { orderId: 'O1', status: 'open', rejected: undefined }],
    ['status:rejected with positive filled', { status: 'rejected', filled: 0.5 }],
    ['status:rejected with string zero filled', { status: 'rejected', filled: '0' }],
    ['status:rejected with NaN filled', { status: 'rejected', filled: Number.NaN }],
    ['status:rejected with undefined filled', { status: 'rejected', filled: undefined }],
    ['error string without rejection signal', { orderId: 'O1', error: 'timeout' }],
    ['truthy non-string error', { orderId: 'O1', error: { code: 500 } }]
  ])('returns unknown for ambiguous or contradictory receipt (%s)', (_label, receipt) => {
    expect(parsePlaceResult(receipt)).toEqual({ kind: 'unknown' })
  })
})
