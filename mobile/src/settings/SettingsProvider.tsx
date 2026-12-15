import * as SecureStore from 'expo-secure-store';
import {
  createContext,
  PropsWithChildren,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react';
import { Platform } from 'react-native';

const SETTINGS_KEY = 'mobile_device_settings';

export type CameraFacing = 'front' | 'back';
export type PhotoQuality = 'small' | 'balanced' | 'high';
export type AutoDismissSeconds = 0 | 3 | 5 | 10;

export type DeviceSettings = {
  cameraFacing: CameraFacing;
  photoQuality: PhotoQuality;
  autoDismissSeconds: AutoDismissSeconds;
};

const DEFAULT_SETTINGS: DeviceSettings = {
  cameraFacing: 'front',
  photoQuality: 'balanced',
  autoDismissSeconds: 0,
};

type SettingsContextValue = {
  settings: DeviceSettings;
  updateSettings: (changes: Partial<DeviceSettings>) => Promise<void>;
};

const SettingsContext = createContext<SettingsContextValue | null>(null);

function parseSettings(raw: string | null): DeviceSettings {
  if (!raw) return DEFAULT_SETTINGS;
  try {
    const data = JSON.parse(raw) as Partial<DeviceSettings>;
    return {
      cameraFacing: data.cameraFacing === 'back' ? 'back' : 'front',
      photoQuality:
        data.photoQuality === 'small' || data.photoQuality === 'high'
          ? data.photoQuality
          : 'balanced',
      autoDismissSeconds:
        data.autoDismissSeconds === 3 ||
        data.autoDismissSeconds === 5 ||
        data.autoDismissSeconds === 10
          ? data.autoDismissSeconds
          : 0,
    };
  } catch {
    return DEFAULT_SETTINGS;
  }
}

export function SettingsProvider({ children }: PropsWithChildren) {
  const [settings, setSettings] = useState<DeviceSettings>(DEFAULT_SETTINGS);

  useEffect(() => {
    if (Platform.OS === 'web') return;
    let active = true;
    void SecureStore.getItemAsync(SETTINGS_KEY)
      .then((raw) => {
        if (active) setSettings(parseSettings(raw));
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, []);

  const updateSettings = useCallback(async (changes: Partial<DeviceSettings>) => {
    setSettings((current) => {
      const next = { ...current, ...changes };
      if (Platform.OS !== 'web') {
        void SecureStore.setItemAsync(SETTINGS_KEY, JSON.stringify(next)).catch(
          () => undefined,
        );
      }
      return next;
    });
  }, []);

  const value = useMemo(
    () => ({ settings, updateSettings }),
    [settings, updateSettings],
  );

  return <SettingsContext.Provider value={value}>{children}</SettingsContext.Provider>;
}

export function useDeviceSettings(): SettingsContextValue {
  const context = useContext(SettingsContext);
  if (!context) {
    throw new Error('useDeviceSettings must be used inside SettingsProvider.');
  }
  return context;
}
