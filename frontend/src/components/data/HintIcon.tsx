import { Info } from 'lucide-react'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/ui/tooltip'

/** The small info sign after a label, with its text on hover. */
export function HintIcon({ hint }: { hint: string }) {
  return (
    <TooltipProvider delayDuration={300}>
      <Tooltip>
        <TooltipTrigger asChild>
          <span className="cursor-help" data-hint={hint}>
            <Info size={12} strokeWidth={1.75} className="text-text-secondary" />
          </span>
        </TooltipTrigger>
        <TooltipContent>
          <p className="max-w-xs font-mono text-xs">{hint}</p>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}
