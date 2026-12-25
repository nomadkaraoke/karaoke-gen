/** "2 (6 credits)" for the admin users pages, or null when nothing was refunded. */
export function formatRefunds(user: { refund_count?: number; refunded_credits?: number }): string | null {
  if (!user.refund_count) return null
  const credits = user.refunded_credits ?? 0
  return `${user.refund_count} (${credits} ${credits === 1 ? "credit" : "credits"})`
}
