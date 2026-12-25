import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import ReviewChangesModal from '../modals/ReviewChangesModal'
import type { CorrectionData } from '@/lib/lyrics-review/types'

const mockAudition = jest.fn()
jest.mock('../PreviewVideoSection', () => {
  const React = require('react')
  return {
    __esModule: true,
    default: React.forwardRef(function MockPreview(_props: unknown, ref: unknown) {
      React.useImperativeHandle(ref, () => ({ auditionInstrumental: mockAudition }))
      return <div>Preview</div>
    }),
  }
})
jest.mock('../BackingVocalsWaveform', () => ({
  __esModule: true,
  default: ({ onSeek, source, label }: { onSeek: (t: number) => void; source: string; label?: string }) => (
    <button data-testid={`waveform-${source}`} onClick={() => onSeek(12.5)}>{label}</button>
  ),
}))

const option = (id: string) => ({ id, label: id, audio_url: `http://x/${id}.ogg` })

function renderModal(ids: string[], autoConfident = false) {
  const onSelectInstrumental = jest.fn()
  render(
    <ReviewChangesModal
      open
      onClose={jest.fn()}
      onSubmit={jest.fn()}
      apiClient={{ getWaveformData: jest.fn() } as any}
      completesReview
      offerInlineChoice
      autoConfident={autoConfident}
      recommendedSelection="with_backing"
      currentSelection="with_backing"
      onSelectInstrumental={onSelectInstrumental}
      data={
        {
          corrections: [],
          corrected_segments: [{ text: 'Hello', words: [], start_time: 0, end_time: 1 }],
          instrumental_options: ids.map(option),
        } as unknown as CorrectionData
      }
    />
  )
  return onSelectInstrumental
}

describe('ReviewChangesModal with two versions of the backing vocals', () => {
  beforeEach(() => mockAudition.mockClear())

  it('offers both versions, each with its own waveform', async () => {
    const onSelect = renderModal(['clean', 'with_backing', 'reduced_backing'])
    expect(screen.getAllByRole('radio')).toHaveLength(4) // full, reduced, clean, advanced
    expect(screen.getByText(/There are two versions of the backing vocals/)).toBeInTheDocument()
    expect(screen.getByTestId('waveform-with_backing')).toHaveTextContent(/^Backing vocals/)
    expect(screen.getByTestId('waveform-reduced_backing')).toHaveTextContent(/^Reduced backing vocals/)

    await userEvent.click(screen.getByLabelText('Instrumental + reduced backing vocals'))
    expect(onSelect).toHaveBeenLastCalledWith('reduced_backing')
    expect(mockAudition).toHaveBeenLastCalledWith('reduced_backing')
  })

  it('clicking a waveform picks and plays that version from there', async () => {
    const onSelect = renderModal(['clean', 'with_backing', 'reduced_backing'])
    await userEvent.click(screen.getByTestId('waveform-reduced_backing'))
    expect(onSelect).toHaveBeenLastCalledWith('reduced_backing')
    expect(mockAudition).toHaveBeenLastCalledWith('reduced_backing', 12.5)
    await userEvent.click(screen.getByTestId('waveform-with_backing'))
    expect(onSelect).toHaveBeenLastCalledWith('with_backing')
  })

  it('recommends neither version, even when the scorer was confident', () => {
    renderModal(['clean', 'with_backing', 'reduced_backing'], true)
    expect(screen.queryByText(/✓/)).not.toBeInTheDocument()
  })

  it('still shows the recommendation when there is only one version', () => {
    renderModal(['clean', 'with_backing'], true)
    expect(screen.getByText(/✓/)).toBeInTheDocument()
  })

  it('is unchanged when there is only one version', () => {
    renderModal(['clean', 'with_backing'])
    expect(screen.getAllByRole('radio')).toHaveLength(3)
    expect(screen.queryByText(/There are two versions/)).not.toBeInTheDocument()
    expect(screen.queryByTestId('waveform-reduced_backing')).not.toBeInTheDocument()
  })
})
