import { describe, expect, it } from 'vitest'
import { aiSetupSubtitle } from '@/components/ai/aiSetupSubtitle'

describe('aiSetupSubtitle', () => {
  it('never mentions APCOM AI on a self-hosted install', () => {
    expect(aiSetupSubtitle(false, false)).not.toContain('APCOM AI')
    expect(aiSetupSubtitle(false, true)).not.toContain('APCOM AI')
  })

  it('says hosted agents run on APCOM AI by default', () => {
    expect(aiSetupSubtitle(true, false)).toContain('already run on APCOM AI')
  })

  it('does not claim APCOM AI once a hosted org saved its own model', () => {
    expect(aiSetupSubtitle(true, true)).not.toContain('already run')
  })
})
