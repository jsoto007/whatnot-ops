import { GIFT_EMOJI, GIFT_TOGGLE_LABEL } from '../lib/labels'

/**
 * The 🎁 button beside a product picker: grey when off, golden when on. With it on, choosing a
 * product gives it to the buyer as a gift (a unit leaves stock, no money moves) instead of
 * naming or changing the sale's product.
 */
export function GiftToggle({ on, onChange, disabled }: { on: boolean; onChange: (on: boolean) => void; disabled?: boolean }) {
  return (
    <button type="button" className={'gift-toggle' + (on ? ' on' : '')} aria-pressed={on} aria-label={GIFT_TOGGLE_LABEL} title={GIFT_TOGGLE_LABEL} disabled={disabled} onClick={() => onChange(!on)} data-testid="gift-toggle">
      <span className="gift-emoji" aria-hidden="true">
        {GIFT_EMOJI}
      </span>
      <span>{on ? 'Gift' : 'Gift?'}</span>
    </button>
  )
}
