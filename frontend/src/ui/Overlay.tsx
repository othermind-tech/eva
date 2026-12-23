import type { ReactNode } from 'react'
import * as RDialog from '@radix-ui/react-dialog'
import * as RPopover from '@radix-ui/react-popover'
import * as RMenu from '@radix-ui/react-dropdown-menu'
import { X } from 'lucide-react'
import { cn } from '@/lib/utils'
import { IconButton } from './Button'

/* ---------------------------------------------------------------- Dialog */
interface DialogProps {
  open: boolean
  onOpenChange?: (open: boolean) => void
  title: ReactNode
  description?: ReactNode
  icon?: ReactNode
  tone?: 'accent' | 'warn' | 'bad'
  /** 'full' fills the window (Settings); 'md' is a centred card; below 900px both become a bottom sheet / full screen. */
  size?: 'md' | 'full'
  width?: number
  /** A dialog that needs an answer (an approval): no close button, Escape and outside clicks do nothing. */
  requireAnswer?: boolean
  footer?: ReactNode
  /** Replaces the default header (Settings draws its own). */
  bare?: boolean
  children: ReactNode
}

export function Dialog({ open, onOpenChange, title, description, icon, tone = 'accent', size = 'md', width, requireAnswer, footer, bare, children }: DialogProps) {
  return (
    <RDialog.Root open={open} onOpenChange={requireAnswer ? undefined : onOpenChange}>
      <RDialog.Portal>
        <RDialog.Overlay className="u-overlay" />
        <RDialog.Content
          className={cn('u-dialog', size === 'full' && 'u-full')}
          style={size === 'md' && width ? { width: `min(${width}px, calc(100vw - 24px))` } : undefined}
          onEscapeKeyDown={requireAnswer ? e => e.preventDefault() : undefined}
          onInteractOutside={requireAnswer ? e => e.preventDefault() : undefined}
          aria-describedby={description ? undefined : undefined}
        >
          {bare ? (
            <>
              <RDialog.Title className="u-sr">{title}</RDialog.Title>
              <RDialog.Description className="u-sr">{description ?? title}</RDialog.Description>
            </>
          ) : (
            <div className="u-dlg-head">
              {icon && <span className={cn('u-dlg-ico', tone !== 'accent' && `u-${tone}`)}>{icon}</span>}
              <div className="u-grow">
                <RDialog.Title style={{ margin: 0, font: 'inherit' }}>{title}</RDialog.Title>
                <RDialog.Description className="u-faint" style={{ margin: 0, fontWeight: 400, fontSize: 'var(--fs-xs)' }}>{description ?? ''}</RDialog.Description>
              </div>
              {!requireAnswer && (
                <RDialog.Close asChild><IconButton label="Close"><X size={16} /></IconButton></RDialog.Close>
              )}
            </div>
          )}
          {bare ? children : <div className="u-dlg-body">{children}</div>}
          {footer && <div className="u-dlg-foot">{footer}</div>}
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  )
}

/* ---------------------------------------------------------------- Popover */
interface PopoverProps {
  trigger: ReactNode
  children: ReactNode
  open?: boolean
  onOpenChange?: (o: boolean) => void
  align?: 'start' | 'center' | 'end'
  side?: 'top' | 'bottom' | 'left' | 'right'
  width?: number
}
export function Popover({ trigger, children, open, onOpenChange, align = 'start', side = 'bottom', width }: PopoverProps) {
  return (
    <RPopover.Root open={open} onOpenChange={onOpenChange}>
      <RPopover.Trigger asChild>{trigger}</RPopover.Trigger>
      <RPopover.Portal>
        <RPopover.Content className="u-pop-rt" align={align} side={side} sideOffset={6} collisionPadding={8} style={width ? { width } : undefined}>
          {children}
        </RPopover.Content>
      </RPopover.Portal>
    </RPopover.Root>
  )
}

/* ---------------------------------------------------------------- Menu */
interface MenuProps {
  trigger: ReactNode
  children: ReactNode
  align?: 'start' | 'center' | 'end'
  side?: 'top' | 'bottom' | 'left' | 'right'
  width?: number
  open?: boolean
  onOpenChange?: (o: boolean) => void
}
export function Menu({ trigger, children, align = 'start', side = 'bottom', width, open, onOpenChange }: MenuProps) {
  return (
    <RMenu.Root open={open} onOpenChange={onOpenChange}>
      <RMenu.Trigger asChild>{trigger}</RMenu.Trigger>
      <RMenu.Portal>
        <RMenu.Content className="u-pop-rt" align={align} side={side} sideOffset={6} collisionPadding={8} style={width ? { width } : undefined}>
          {children}
        </RMenu.Content>
      </RMenu.Portal>
    </RMenu.Root>
  )
}

interface MenuItemProps { icon?: ReactNode; onSelect?: () => void; danger?: boolean; disabled?: boolean; trailing?: ReactNode; children: ReactNode }
export function MenuItem({ icon, onSelect, danger, disabled, trailing, children }: MenuItemProps) {
  return (
    <RMenu.Item className={cn('u-menu-item', danger && 'u-danger')} onSelect={onSelect} disabled={disabled}>
      {icon}
      <span className="u-grow">{children}</span>
      {trailing && <span className="u-sub">{trailing}</span>}
    </RMenu.Item>
  )
}
export const MenuSeparator = () => <RMenu.Separator className="u-menu-sep" />
export const MenuLabel = ({ children }: { children: ReactNode }) => <RMenu.Label className="u-menu-label">{children}</RMenu.Label>
export const MenuHead = ({ children }: { children: ReactNode }) => <div className="u-menu-head">{children}</div>
