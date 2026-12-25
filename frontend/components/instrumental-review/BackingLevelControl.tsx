'use client'

import { useLocale, useTranslations } from 'next-intl'
import { Slider } from '@/components/ui/slider'

interface BackingLevelControlProps {
  /** Gain relative to the natural mix: 1 = as loud as in the song. */
  level: number
  maxLevel: number
  onChange: (level: number) => void
  disabled?: boolean
}

/** How loud the backing vocals are in the final instrumental. The caller plays the
 *  live preview; this is just the control. */
export function BackingLevelControl({ level, maxLevel, onChange, disabled }: BackingLevelControlProps) {
  const t = useTranslations('instrumentalReview.backingLevel')
  const locale = useLocale()
  const percent = new Intl.NumberFormat(locale, { style: 'percent', maximumFractionDigits: 0 }).format(level)
  return (
    <div className="space-y-2" data-testid="backing-level-control">
      <div className="flex items-center justify-between gap-3 text-sm">
        <span id="backing-level-label" className="font-medium">{t('label')}</span>
        <span className="tabular-nums text-muted-foreground" data-testid="backing-level-value">{percent}</span>
      </div>
      <Slider
        aria-labelledby="backing-level-label"
        aria-valuetext={percent}
        min={0}
        max={Math.round(maxLevel * 100)}
        step={5}
        value={[Math.round(level * 100)]}
        onValueChange={([value]) => onChange(value / 100)}
        disabled={disabled}
      />
      <p className="text-xs text-muted-foreground">{t('help')}</p>
    </div>
  )
}

export default BackingLevelControl
