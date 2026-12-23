import { BRAND } from '@/lib/brand'

/**
 * The support address from the brand file, or null when it has none (there is then no Support row). Read loosely, so a brand file without the
 * field still compiles.
 */
export const SUPPORT_EMAIL: string | null = (BRAND as { supportEmail?: string | null }).supportEmail ?? null

/**
 * Where the current privacy policy is published. Shown as selectable plain text on the Privacy policy row; never a link, nothing in the app
 * opens it.
 */
export const PUBLIC_REPO_URL = 'https://github.com/othermind-tech/eva'
