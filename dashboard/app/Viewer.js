'use client';

import { createContext, useContext } from 'react';

// Who is looking at the board: null for the owner, or a viewer key
// ('second') whose ticks are kept separately (lib/marks.js). Set once by the
// root layout from the signed-in email.
const ViewerContext = createContext(null);

export function ViewerProvider({ viewer, children }) {
  return <ViewerContext.Provider value={viewer}>{children}</ViewerContext.Provider>;
}

export function useViewer() {
  return useContext(ViewerContext);
}
