import { forwardRef, type ButtonHTMLAttributes } from 'react'
import { Loader2 } from 'lucide-react'
import { cn } from '@/lib/utils'

type Variant = 'default' | 'primary' | 'danger' | 'ghost'

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant
  size?: 'sm' | 'md'
  loading?: boolean
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { variant = 'default', size = 'md', loading, className, children, disabled, type = 'button', ...rest }, ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      disabled={disabled || loading}
      className={cn('u-btn', variant === 'primary' && 'u-primary', variant === 'danger' && 'u-danger', variant === 'ghost' && 'u-ghost', size === 'sm' && 'u-sm', className)}
      {...rest}
    >
      {loading && <Loader2 size={14} className="u-spin" aria-hidden />}
      {children}
    </button>
  )
})

interface IconButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  /** Required: an icon-only control needs a name for screen readers. */
  label: string
  pressed?: boolean
}

export const IconButton = forwardRef<HTMLButtonElement, IconButtonProps>(function IconButton(
  { label, pressed, className, children, type = 'button', ...rest }, ref,
) {
  return (
    <button ref={ref} type={type} aria-label={label} aria-pressed={pressed} className={cn('u-icon-btn', className)} {...rest}>
      {children}
    </button>
  )
})
