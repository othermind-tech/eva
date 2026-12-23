import { useState, type ReactNode } from 'react'
import { Bell, Clock, FolderOpen, Settings, Shield, Trash2, Wallet } from 'lucide-react'
import {
  AlertChip, AlertHost, AlertsTab, Badge, Button, Card, Chip, Collapsible, Dialog, IconButton, Input, Kbd, List, ListRow, Menu, MenuItem, MenuLabel, MenuSeparator,
  Popover, SearchBox, Segmented, Select, SettingRow, StatusDot, Switch, TabPanel, Tabs, Textarea, useAlerts, useAppearance,
} from '@/ui'

/** Hidden page (/ui-kit): every shared component in every theme, accent, density and text size. Used to review the look and to catch contrast problems. */
function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section style={{ margin: '28px 0' }}>
      <h2 style={{ fontSize: 'var(--fs-lg)', fontWeight: 600, margin: '0 0 12px' }}>{title}</h2>
      <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>{children}</div>
    </section>
  )
}

export default function UiKitPage() {
  const ap = useAppearance()
  const [sw, setSw] = useState(true)
  const [seg, setSeg] = useState('a')
  const [sel, setSel] = useState('one')
  const [tab, setTab] = useState('t1')
  const [dlg, setDlg] = useState(false)
  const [panelOpen, setPanelOpen] = useState(false)
  const raise = useAlerts(s => s.raise)
  const resolve = useAlerts(s => s.resolve)
  const setLocked = useAlerts(s => s.setLocked)
  const lockedOn = useAlerts(s => s.locked !== null)

  return (
    <div style={{ height: '100vh', overflow: 'auto', background: 'var(--bg)', color: 'var(--text)', padding: '16px 24px 64px' }}>
      <div style={{ maxWidth: 960, margin: '0 auto' }}>
        <h1 style={{ fontSize: 'var(--fs-xl)', fontWeight: 600 }}>EVA UI kit</h1>
        <p className="u-muted">Review page for the shared components. Not linked from the app.</p>

        <Section title="Appearance">
          <Segmented label="Theme" value={ap.theme} onChange={ap.setTheme} options={[{ value: 'system', label: 'System' }, { value: 'dark', label: 'Dark' }, { value: 'light', label: 'Light' }]} />
          <Segmented label="Accent" value={ap.accent} onChange={ap.setAccent} options={['default', 'blue', 'violet', 'green', 'amber'].map(v => ({ value: v as typeof ap.accent, label: v }))} />
          <Segmented label="Density" value={ap.density} onChange={ap.setDensity} options={[{ value: 'compact', label: 'Compact' }, { value: 'normal', label: 'Normal' }, { value: 'comfy', label: 'Comfortable' }]} />
          <Segmented label="Text size" value={ap.text} onChange={ap.setText} options={[{ value: 'normal', label: 'Normal' }, { value: 'large', label: 'Large' }]} />
        </Section>

        <Section title="Buttons">
          <Button>Default</Button><Button variant="primary">Primary</Button><Button variant="danger">Danger</Button><Button variant="ghost">Ghost</Button>
          <Button size="sm">Small</Button><Button loading>Loading</Button><Button disabled>Disabled</Button>
          <IconButton label="Settings"><Settings size={16} /></IconButton><IconButton label="Alerts" pressed><Bell size={16} /></IconButton><IconButton label="Delete"><Trash2 size={16} /></IconButton>
        </Section>

        <Section title="Chips, badges, status">
          <Chip>Model · deepseek-flash</Chip><Chip accent>Accent chip</Chip><Chip expanded>Open</Chip>
          <Badge>neutral</Badge><Badge tone="ok">ok</Badge><Badge tone="warn">warn</Badge><Badge tone="bad">bad</Badge><Badge tone="accent">accent</Badge><Badge scope>This chat</Badge>
          <StatusDot tone="ok" /><StatusDot tone="warn" /><StatusDot tone="bad" /><Kbd>Ctrl K</Kbd>
        </Section>

        <Section title="Form controls">
          <Input placeholder="Text input" style={{ width: 220 }} />
          <SearchBox icon={<FolderOpen size={14} />} placeholder="Search…" style={{ width: 220 }} />
          <Select label="Example select" value={sel} onValueChange={setSel} options={[{ value: 'one', label: 'Option one' }, { value: 'two', label: 'Option two', hint: 'default' }, { value: 'three', label: 'Option three' }]} />
          <Switch label="Example switch" checked={sw} onCheckedChange={setSw} />
          <Segmented label="Example segmented" value={seg} onChange={setSeg} options={[{ value: 'a', label: 'Grid' }, { value: 'b', label: 'List' }]} />
          <Textarea rows={3} placeholder="Multi-line" style={{ width: 320 }} />
        </Section>

        <Section title="Setting rows">
          <div style={{ width: '100%', maxWidth: 720 }}>
            <SettingRow title="Reasoning effort" help="How much EVA thinks before answering." scope="This chat" control={<Segmented label="Effort" value={seg} onChange={setSeg} options={[{ value: 'a', label: 'Low' }, { value: 'b', label: 'High' }]} />} />
            <SettingRow title="Ask before running tools" help="Applies to new chats." scope="New chats" control={<Switch label="Ask before running tools" checked={sw} onCheckedChange={setSw} />} />
          </div>
        </Section>

        <Section title="Menus, popovers, dialogs, tabs">
          <Menu trigger={<Button>Menu</Button>} width={220}>
            <MenuLabel>Chat</MenuLabel>
            <MenuItem icon={<Settings size={14} />}>Settings</MenuItem>
            <MenuItem icon={<Shield size={14} />}>Capabilities</MenuItem>
            <MenuSeparator />
            <MenuItem danger icon={<Trash2 size={14} />}>Delete</MenuItem>
          </Menu>
          <Popover trigger={<Button>Popover</Button>} width={280}><div style={{ padding: 8 }}>Short helper content with a <b>link</b>.</div></Popover>
          <Button onClick={() => setDlg(true)}>Dialog</Button>
          <Dialog open={dlg} onOpenChange={setDlg} title="Example dialog" description="Optional helper line" icon={<Shield size={14} />}
            footer={<><span className="u-grow" /><Button onClick={() => setDlg(false)}>Cancel</Button><Button variant="primary" onClick={() => setDlg(false)}>Save</Button></>}>
            Body text. Escape or an outside click closes it.
          </Dialog>
          <div style={{ width: '100%' }}>
            <Tabs label="Example tabs" value={tab} onValueChange={setTab} tabs={[{ value: 't1', label: 'Alerts', count: 3 }, { value: 't2', label: 'Notifications' }, { value: 't3', label: 'Activity' }]}>
              <TabPanel value="t1"><p className="u-muted">First tab</p></TabPanel><TabPanel value="t2"><p className="u-muted">Second tab</p></TabPanel><TabPanel value="t3"><p className="u-muted">Third tab</p></TabPanel>
            </Tabs>
          </div>
        </Section>

        <Section title="Cards, lists, collapsible">
          <Card style={{ width: 260 }}>A card with some content.</Card>
          <div style={{ width: 360 }}>
            <List><ListRow><span className="u-grow">Plain row</span><Badge>3</Badge></ListRow><ListRow onClick={() => undefined}><span className="u-grow">Clickable row</span></ListRow></List>
          </div>
          <div style={{ width: 280 }}><Collapsible title="Group" count={2}><div style={{ padding: '4px 14px' }}>Collapsible content</div></Collapsible></div>
        </Section>

        <Section title="Alerts (card first, then the Alerts tab; backend card is locked)">
          <Button onClick={() => raise({ id: 'steplimit', tone: 'warn', icon: Clock, group: 'decision', title: 'Step limit reached (25/25).', text: 'EVA has used all 25 steps for this part of the task. Allow more?', actions: [{ label: 'Stop here', onClick: () => undefined, resolves: true }, { label: 'Allow more', onClick: () => undefined, resolves: true, primary: true }, { label: 'Keep going for this task', onClick: () => undefined, resolves: true }] })}>Raise step limit</Button>
          <Button onClick={() => raise({ id: 'balance', tone: 'warn', icon: Wallet, group: 'problem', title: 'DeepSeek has no usable credit.', text: 'Runs on this provider will fail until credit is added.', actions: [{ label: 'Open providers', onClick: () => undefined }] })}>Raise no credit</Button>
          <Button onClick={() => raise({ id: 'rules', tone: 'warn', icon: Shield, group: 'decision', title: '2 changes to this project’s rules', text: 'are waiting for your approval.', actions: [{ label: 'Review', onClick: () => undefined }] })}>Raise rules changes</Button>
          <Button onClick={() => (lockedOn ? setLocked(null) : setLocked({ id: 'backend', tone: 'bad', title: 'EVA’s backend is unreachable.', text: 'Check that the backend service is running.' }))}>{lockedOn ? 'Backend is back' : 'Backend unreachable'}</Button>
          <Button variant="ghost" onClick={() => ['steplimit', 'balance', 'rules'].forEach(resolve)}>Clear</Button>
          <AlertChip expanded={panelOpen} onClick={() => setPanelOpen(o => !o)} />
          {panelOpen && <div style={{ width: 380, border: '1px solid var(--border)', borderRadius: 'var(--r-surf)', background: 'var(--surface-1)', minHeight: 120 }}><AlertsTab /></div>}
        </Section>
      </div>
      <AlertHost />
    </div>
  )
}
