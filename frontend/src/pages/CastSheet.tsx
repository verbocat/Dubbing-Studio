import { Link, useParams } from 'react-router'
import CastTable from '../components/CastTable'
import { useFetch } from '../lib/hooks'
import type { Project } from '../lib/types'

export default function CastSheet() {
  const { id = '' } = useParams()
  const { data } = useFetch<Project>(`/projects/${id}`)
  return (
    <div className="mx-auto max-w-5xl p-4 sm:p-6">
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="m-0 mr-auto font-display text-2xl font-semibold">Cast sheet{data ? `: ${data.name}` : ''}</h1>
        <Link to={`/projects/${id}/studio`}>Open studio</Link>
        <Link to={`/projects/${id}/qc`}>QC report</Link>
      </div>
      <CastTable projectId={id} />
    </div>
  )
}
