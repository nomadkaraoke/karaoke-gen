"use client"

import { useState } from "react"
import { useTranslations } from "next-intl"
import { AlertTriangle } from "lucide-react"
import { BuyCreditsDialog } from "./BuyCreditsDialog"

/** Shown when new videos are refused because a refund left the credit balance below zero. */
export function NegativeBalanceNotice({ balance }: { balance: number }) {
  const t = useTranslations("credits")
  const tFlow = useTranslations("jobFlow")
  const [buying, setBuying] = useState(false)

  return (
    <div
      role="alert"
      data-testid="negative-balance-notice"
      className="flex w-full items-start gap-2 rounded-lg p-3 border border-amber-500/30 bg-amber-500/10"
    >
      <AlertTriangle className="w-5 h-5 text-amber-500 shrink-0 mt-0.5" />
      <div className="text-sm" style={{ color: "var(--text)" }}>
        <p>{t("negativeBalance", { balance })}</p>
        <button
          type="button"
          onClick={() => setBuying(true)}
          className="inline-block mt-1 text-sm font-medium underline"
          style={{ color: "var(--brand-pink)" }}
        >
          {tFlow("buyCredits")}
        </button>
      </div>
      <BuyCreditsDialog open={buying} onClose={() => setBuying(false)} />
    </div>
  )
}
