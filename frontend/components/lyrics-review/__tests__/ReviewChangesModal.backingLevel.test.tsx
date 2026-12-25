import { fireEvent, render, screen } from '@testing-library/react'
import ReviewChangesModal from '../modals/ReviewChangesModal'
import type { CorrectionData } from '@/lib/lyrics-review/types'
import type { BackingMixInfo } from '@/lib/api'

const mockAudition = jest.fn()
const previewProps = jest.fn()
jest.mock('../PreviewVideoSection', () => {
  const React = require('react')
  return {
    __esModule: true,
    default: React.forwardRef(function MockPreview(props: unknown, ref: unknown) {
      previewProps(props)
      React.useImperativeHandle(ref, () => ({ auditionInstrumental: mockAudition }))
      return <div>Preview</div>
    }),
  }
})
jest.mock('../BackingVocalsWaveform', () => ({ __esModule: true, default: () => null }))

const MIX: BackingMixInfo = {
  default_level: 0.7,
  max_level: 1.5,
  saved_level: null,
  sources: {
    with_backing: { ratio: 1.4, backing_audio_url: 'http://x/backing.ogg' },
    reduced_backing: { ratio: 1.2, backing_audio_url: 'http://x/reduced.ogg' },
  },
}

function renderModal(props: Partial<React.ComponentProps<typeof ReviewChangesModal>> = {}) {
  const onBackingLevelChange = jest.fn()
  const utils = render(
    <ReviewChangesModal
      open
      onClose={jest.fn()}
      onSubmit={jest.fn()}
      apiClient={{ getWaveformData: jest.fn() } as any}
      completesReview
      offerInlineChoice
      recommendedSelection="with_backing"
      currentSelection="with_backing"
      onSelectInstrumental={jest.fn()}
      backingMix={MIX}
      backingLevel={0.7}
      onBackingLevelChange={onBackingLevelChange}
      data={{
        corrections: [],
        corrected_segments: [{ text: 'Hello', words: [], start_time: 0, end_time: 1 }],
        instrumental_options: ['clean', 'with_backing', 'reduced_backing'].map((id) => ({
          id, label: id, audio_url: `http://x/${id}.ogg`,
        })),
      } as unknown as CorrectionData}
      {...props}
    />
  )
  return { onBackingLevelChange, ...utils }
}

const lastPreview = () => previewProps.mock.calls[previewProps.mock.calls.length - 1][0]

describe('ReviewChangesModal backing vocals level', () => {
  beforeEach(() => {
    mockAudition.mockClear()
    previewProps.mockClear()
  })

  it('shows the level for a backing selection and previews it live', () => {
    const { onBackingLevelChange } = renderModal()
    expect(screen.getByText('Backing vocals volume')).toBeInTheDocument()
    expect(screen.getByTestId('backing-level-value')).toHaveTextContent('70%')
    expect(lastPreview().backingPreview).toEqual({
      source: 'with_backing', level: 0.7, ratio: 1.4, backingUrl: 'http://x/backing.ogg',
    })

    fireEvent.keyDown(screen.getByRole('slider'), { key: 'ArrowRight' })
    expect(onBackingLevelChange).toHaveBeenLastCalledWith(0.75)
    expect(mockAudition).toHaveBeenLastCalledWith('with_backing')
  })

  it('uses the reduced version’s backing stem when that is chosen', () => {
    renderModal({ currentSelection: 'reduced_backing' })
    expect(lastPreview().backingPreview).toMatchObject({ source: 'reduced_backing', ratio: 1.2 })
  })

  it('has no level for the clean instrumental', () => {
    renderModal({ currentSelection: 'clean' })
    expect(screen.queryByTestId('backing-level-control')).not.toBeInTheDocument()
    expect(lastPreview().backingPreview).toBeNull()
  })

  it('has no level until the preview info has loaded', () => {
    renderModal({ backingMix: null })
    expect(screen.queryByTestId('backing-level-control')).not.toBeInTheDocument()
  })

  it('has no level in advanced mode', () => {
    renderModal({ reviewInstrumentalAnyway: true })
    expect(screen.queryByTestId('backing-level-control')).not.toBeInTheDocument()
  })
})
