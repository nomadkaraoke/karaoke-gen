import { ApiError } from "@/lib/api-error"

/** `error` code of the 402 sent while a refund has left the balance below zero. */
export const NEGATIVE_BALANCE_CODE = "negative_credit_balance"

/** The balance (below zero) behind a "negative balance" 402, or null for any other error. */
export function negativeBalanceFromError(err: unknown): number | null {
  if (!(err instanceof ApiError) || err.status !== 402) return null
  if (err.data?.error !== NEGATIVE_BALANCE_CODE) return null
  return Number(err.data.credits_available)
}
