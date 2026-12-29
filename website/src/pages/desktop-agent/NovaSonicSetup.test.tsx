/** Settings > Computer Use: Amazon Nova Sonic asks for an AWS profile, a region and the owner's confirmation. */
import { beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { api, type AwsConsentStatus } from '../../api/client'
import { renderWithProviders } from '../../test/helpers'
import DuplexVoiceRow from './DuplexVoiceRow'

const NOVA = { name: 'amazon-nova-sonic', label: 'Amazon Nova Sonic', description: 'the gateway’s English', builtin: true, available: true, reason: null, action: null, error: false }
const USE = 'Use Amazon Nova Sonic'
/** The row reads the providers, then the confirmation, then the gate its own: three answers in a row. */
const CHAIN = { timeout: 10_000 }

let grant: { profile: string; region: string } | null
let entry: typeof NOVA | (Omit<typeof NOVA, 'reason' | 'available'> & { reason: string; available: boolean })
let chosen: string
let asked: ReturnType<typeof vi.spyOn>
let confirmed: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  vi.restoreAllMocks()
  grant = null
  entry = NOVA
  chosen = ''
  vi.spyOn(api, 'getDuplexVoiceChoice').mockImplementation(async () => ({ chosen, providers: [entry] }))
  vi.spyOn(api, 'setDuplexVoiceChoice').mockImplementation(async name => { chosen = name; return { chosen: name } })
  asked = vi.spyOn(api, 'awsConsent').mockImplementation(async (service, target) => {
    const { profile, region } = target ?? grant ?? { profile: 'dictation', region: 'us-east-1' }
    const granted = grant?.profile === profile && grant?.region === region
    return {
      service, serviceLabel: 'Amazon Bedrock (Nova Sonic voice)', profile, region, credentialSource: `profile ${profile}`,
      account: '123456789012', arn: 'arn', identityResolved: true, identityDetail: '', granted, reason: '', revokedOnAccountChange: false,
      grant: grant && { ...grant, account: '123456789012', granted_at: '2026-12-28T00:00:00+00:00' },
    } satisfies AwsConsentStatus
  })
  confirmed = vi.spyOn(api, 'grantAwsConsent').mockImplementation(async (_service, shown) => { grant = { profile: shown.profile, region: shown.region }; return {} as never })
  vi.spyOn(api, 'revokeAwsConsent').mockImplementation(async () => { grant = null; return {} as never })
})

it('starts from the dictation profile, and offers Use only after the account is confirmed', async () => {
  renderWithProviders(<DuplexVoiceRow />)
  const profile = await screen.findByLabelText('AWS profile', {}, CHAIN)
  expect(profile).toHaveValue('dictation')
  expect(screen.getByTestId('desktop-agent-live-voice-amazon-nova-sonic')).toHaveTextContent('Chinese worked in our tests')
  expect(screen.queryByText('the gateway’s English')).toBeNull()
  expect(screen.queryByRole('button', { name: USE })).toBeNull()

  await userEvent.clear(profile)
  await userEvent.type(profile, 'voice')
  // While the field differs from what was looked up, nothing can be confirmed.
  expect(screen.queryByRole('button', { name: 'Confirm and enable' })).toBeNull()
  fireEvent.blur(profile)
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  expect(confirmed).toHaveBeenCalledWith('bedrock-voice', { profile: 'voice', region: 'us-east-1', account: '123456789012' }, { profile: 'voice', region: 'us-east-1' })

  await userEvent.click(await screen.findByRole('button', { name: USE }, CHAIN))
  expect(await screen.findByRole('button', { name: 'Turn off Amazon Nova Sonic' }, CHAIN)).toBeVisible()
  expect(screen.queryByLabelText('AWS profile')).toBeNull()
})

it('asks for the profile again once the confirmation is withdrawn, and stays the one to turn off', async () => {
  grant = { profile: 'voice', region: 'eu-north-1' }
  chosen = NOVA.name
  renderWithProviders(<DuplexVoiceRow />)
  await userEvent.click(await screen.findByRole('button', { name: 'Withdraw confirmation' }, CHAIN))
  expect(await screen.findByLabelText('AWS profile', {}, CHAIN)).toBeVisible()
  expect(screen.getByRole('button', { name: 'Turn off Amazon Nova Sonic' })).toBeVisible()
})

it('confirms nothing without a profile name', async () => {
  asked.mockResolvedValue({ profile: '', region: 'us-east-1', granted: false } as AwsConsentStatus)
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByLabelText('AWS profile', {}, CHAIN)).toHaveValue('')
  expect(screen.queryByTestId('aws-consent-bedrock-voice')).toBeNull()
})

it('says what this computer lacks, and offers nothing but to withdraw then', async () => {
  entry = { ...NOVA, available: false, reason: 'Install the AWS CLI first.' }
  const { unmount } = renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByText('Install the AWS CLI first.', {}, CHAIN)).toBeVisible()
  await waitFor(() => expect(asked).toHaveBeenCalled(), CHAIN)
  expect(screen.queryByRole('button', { name: USE })).toBeNull()
  expect(screen.queryByLabelText('AWS profile')).toBeNull()
  unmount()

  grant = { profile: 'voice', region: 'us-east-1' }
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByRole('button', { name: 'Withdraw confirmation' }, CHAIN)).toBeVisible()
  expect(screen.queryByRole('button', { name: USE })).toBeNull()
})
