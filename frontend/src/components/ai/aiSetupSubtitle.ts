/**
 * The AI Configuration subtitle. Only hosted editions have APCOM AI, so a
 * self-hosted install is never told its agents "already run" on it.
 */
export function aiSetupSubtitle(hosted: boolean, onOwnModel: boolean): string {
  if (!hosted) return 'Choose the AI model your agents use.'
  if (onOwnModel) return 'Your agents run on your own model. Switch to APCOM AI any time.'
  return 'Your agents already run on APCOM AI. Switch to your own model any time — this is optional.'
}
