import { createContext, useContext } from 'react'
import type { Engine } from './engine'

export const EngineCtx = createContext<Engine | null>(null)
export function useEngine(): Engine {
  const e = useContext(EngineCtx)
  if (!e) throw new Error('useEngine outside Studio')
  return e
}
