const NEGATIVE_ORDER_STATUSES = new Set(['rejected', 'failed', 'error'])
const CONFIRMED_CANCEL_STATUSES = new Set(['cancelled', 'canceled'])
const DEFINITIVE_PLACE_REJECTION_PREFIX = 'Order rejected by exchange:'

export function parseDefinitivePlaceError(error: unknown): string | null {
  let message: string | null = null
  if (error instanceof Error) message = error.message
  else if (typeof error === 'string') message = error
  if (message === null || !message.startsWith(DEFINITIVE_PLACE_REJECTION_PREFIX)) return null
  const reason = message.slice(DEFINITIVE_PLACE_REJECTION_PREFIX.length).trim()
  return reason.length > 0 ? reason : 'Order rejected by exchange'
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function hasReceiptError(rec: Record<string, unknown>): boolean {
  const err = rec.error
  if (typeof err === 'string') return err.trim().length > 0
  return err !== undefined && err !== null && err !== false
}

export function receiptFailureReason(result: unknown, fallback: string): string {
  const rec = asRecord(result)
  if (!rec) return fallback
  if (typeof rec.error === 'string' && rec.error.trim().length > 0) return rec.error
  if (typeof rec.reason === 'string' && rec.reason.trim().length > 0) return rec.reason
  if (typeof rec.status === 'string' && rec.status.length > 0) return `${fallback} (status: ${rec.status})`
  return fallback
}

export function isConfirmedCancelReceipt(result: unknown, expectedOrderId: string): boolean {
  const rec = asRecord(result)
  if (!rec || hasReceiptError(rec)) return false
  if ('ok' in rec && rec.ok !== true) return false
  if ('success' in rec && rec.success !== true) return false
  if ('cancelled' in rec && rec.cancelled !== true) return false
  if (rec.orderId !== expectedOrderId) return false
  if (typeof rec.status === 'string') return CONFIRMED_CANCEL_STATUSES.has(rec.status)
  return rec.cancelled === true
}

function isNegativePlaceReceipt(rec: Record<string, unknown>): boolean {
  if (hasReceiptError(rec)) return true
  if ('ok' in rec && rec.ok !== true) return true
  if ('success' in rec && rec.success !== true) return true
  return typeof rec.status === 'string' && NEGATIVE_ORDER_STATUSES.has(rec.status)
}

export type PlaceResultOutcome =
  | { kind: 'ok'; orderId: string; status: string | undefined }
  | { kind: 'rejected'; error: string }
  | { kind: 'unknown' }

export function parsePlaceResult(result: unknown): PlaceResultOutcome {
  const rec = asRecord(result)
  if (!rec) return { kind: 'unknown' }
  if (isNegativePlaceReceipt(rec)) {
    return { kind: 'rejected', error: receiptFailureReason(rec, 'Order rejected by exchange') }
  }
  if (typeof rec.orderId !== 'string' || rec.orderId.length === 0) {
    return { kind: 'unknown' }
  }
  const status = typeof rec.status === 'string' ? rec.status : undefined
  return { kind: 'ok', orderId: rec.orderId, status }
}
