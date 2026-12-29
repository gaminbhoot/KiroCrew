import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import AwsConsentGate from '../../components/AwsConsentGate'
import { SettingsInput, SettingsSelect } from '../../components/settings'
import { api, type AwsConsentStatus } from '../../api/client'
import { i18nT } from '../../i18n/t'

/** Core's own duplex voice provider (`speech_providers.DUPLEX_BUILTIN`). */
export const NOVA_SONIC = 'amazon-nova-sonic'
const SERVICE = 'bedrock-voice'
/** The regions that have the model (`duplex_nova.REGIONS`); any other gives no answer. */
const REGIONS = ['us-east-1', 'us-west-2', 'eu-north-1', 'ap-northeast-1']

/** What the owner confirmed for it. With no target named, the gateway answers for the confirmed
 *  one, or for the profile to start from. */
export function useNovaConsent(enabled: boolean) {
  return useQuery<AwsConsentStatus>({ queryKey: ['awsConsent', SERVICE], queryFn: () => api.awsConsent(SERVICE), enabled })
}

/** The AWS profile and region it runs in, and the owner's confirmation of that account. Both are
 *  kept in the confirmation alone, so there is nothing to save before it. */
export default function NovaSonicSetup({ status }: { status: AwsConsentStatus }) {
  const [draft, setDraft] = useState<string | null>(null)
  const [named, setNamed] = useState<string | null>(null)
  const [picked, setPicked] = useState<string | null>(null)
  const profile = named ?? status.profile
  const region = picked ?? status.region
  if (status.granted) return <AwsConsentGate service={SERVICE} compact target={{ profile: status.profile, region: status.region }} />
  const typed = draft ?? profile
  return (
    <div data-testid="nova-sonic-setup">
      {/* no-config-key: kept in the owner's AWS confirmation, not a config path */}
      <SettingsInput label={i18nT('pages.settings.instancesPanel.aws_profile')} value={typed} onChange={setDraft} onBlur={() => setNamed(typed.trim())} />
      <SettingsSelect label={i18nT('pages.settings.instancesPanel.aws_region')} value={region} options={REGIONS} onChange={setPicked} />
      {typed.trim() && <AwsConsentGate service={SERVICE} compact target={{ profile, region }} targetPending={typed.trim() !== profile} />}
    </div>
  )
}
