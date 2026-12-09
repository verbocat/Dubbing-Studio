import { lazy, Suspense } from 'react'
import { useSel } from '../lib/store'
import { Skeleton, Tabs } from '../components/ui'
import { useStudio, type InspectorTab } from './store'
import SegmentTab from './tabs/SegmentTab'
import ScriptTab from './tabs/ScriptTab'

const DeliveryTab = lazy(() => import('./tabs/DeliveryTab'))
const SpeakersTab = lazy(() => import('./tabs/SpeakersTab'))
const QcTab = lazy(() => import('./tabs/QcTab'))
const MixerTab = lazy(() => import('./tabs/MixerTab'))

export default function Inspector() {
  const ctl = useStudio()
  const tab = useSel(ctl.store, (s) => s.tab)
  return (
    <aside className="flex min-h-0 min-w-0 flex-col border-l border-s4 bg-s1" aria-label="Inspector" data-scope="inspector">
      <Tabs<InspectorTab>
        label="Inspector tabs"
        value={tab}
        onChange={(t) => ctl.set({ tab: t })}
        tabs={[
          { id: 'segment', label: 'Segment' },
          { id: 'script', label: 'Script' },
          { id: 'delivery', label: 'Delivery' },
          { id: 'speakers', label: 'Speakers' },
          { id: 'qc', label: 'QC' },
          { id: 'mixer', label: 'Mixer' },
        ]}
      />
      <div className="min-h-0 flex-1 overflow-y-auto" role="tabpanel">
        <Suspense fallback={<Skeleton className="m-3 h-40" />}>
          {tab === 'segment' && <SegmentTab />}
          {tab === 'script' && <ScriptTab />}
          {tab === 'delivery' && <DeliveryTab />}
          {tab === 'speakers' && <SpeakersTab />}
          {tab === 'qc' && <QcTab />}
          {tab === 'mixer' && <MixerTab />}
        </Suspense>
      </div>
    </aside>
  )
}
