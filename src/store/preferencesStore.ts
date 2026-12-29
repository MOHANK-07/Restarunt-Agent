import { create } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";

interface PreferencesState {
  soundEnabled: boolean;
  setSoundEnabled: (enabled: boolean) => void;
}

/** Device preferences only. Orders are never stored in localStorage. */
export const usePreferencesStore = create<PreferencesState>()(
  persist(
    (set) => ({
      soundEnabled: true,
      setSoundEnabled: (soundEnabled) => set({ soundEnabled }),
    }),
    {
      name: "baratie:preferences",
      storage: createJSONStorage(() => localStorage),
    },
  ),
);
