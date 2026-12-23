import InlineDisclosure from './InlineDisclosure'

interface Props {
  content: string
  collapsed: boolean
  onToggle: () => void
}

export default function ReasoningBlock({ content, collapsed, onToggle }: Props) {
  return (
    <InlineDisclosure summary="Reasoning" open={!collapsed} onOpenChange={onToggle}>
      <p className="u-reasoning">{content}</p>
    </InlineDisclosure>
  )
}
