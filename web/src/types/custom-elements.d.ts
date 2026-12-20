/**
 * JSX typings for the custom elements we render from React 19.
 *
 * React 19 assigns properties to custom elements when the property exists on
 * the element instance and falls back to attributes otherwise, so Calcite and
 * ArcGIS map components can be used directly without wrapper packages.
 */
import type EsriMap from "@arcgis/core/Map.js";
import type { ArcgisScene } from "@arcgis/map-components/components/arcgis-scene/customElement";
import type { Button } from "@esri/calcite-components/components/calcite-button/customElement";
import type { Chip } from "@esri/calcite-components/components/calcite-chip/customElement";
import type { Dialog } from "@esri/calcite-components/components/calcite-dialog/customElement";
import type { Icon } from "@esri/calcite-components/components/calcite-icon/customElement";
import type { Loader } from "@esri/calcite-components/components/calcite-loader/customElement";
import type { Notice } from "@esri/calcite-components/components/calcite-notice/customElement";
import type { Progress } from "@esri/calcite-components/components/calcite-progress/customElement";
import type { Slider } from "@esri/calcite-components/components/calcite-slider/customElement";
import type { Switch } from "@esri/calcite-components/components/calcite-switch/customElement";
import type { CSSProperties, Key, ReactNode, Ref } from "react";

type EventProps = {
  onClick?: (event: MouseEvent) => void;
  onKeyDown?: (event: KeyboardEvent) => void;
  onMouseEnter?: (event: MouseEvent) => void;
  onMouseLeave?: (event: MouseEvent) => void;
  onPointerEnter?: (event: PointerEvent) => void;
  onPointerLeave?: (event: PointerEvent) => void;
  onFocus?: (event: FocusEvent) => void;
  onBlur?: (event: FocusEvent) => void;
};

type CommonProps<T = HTMLElement> = EventProps & {
  children?: ReactNode;
  key?: Key;
  ref?: Ref<T>;
  class?: string;
  style?: CSSProperties;
  slot?: string;
  id?: string;
  title?: string;
  role?: string;
  tabIndex?: number;
  hidden?: boolean;
  "aria-label"?: string;
  "aria-hidden"?: boolean;
  "aria-live"?: "off" | "polite" | "assertive";
};

type ElementProps<T> = CommonProps<T> &
  Omit<Partial<T>, keyof HTMLElement | "children" | keyof CommonProps<T>>;

declare module "react" {
  namespace JSX {
    interface IntrinsicElements {
      "calcite-button": ElementProps<Button>;
      "calcite-chip": ElementProps<Chip>;
      "calcite-dialog": ElementProps<Dialog>;
      "calcite-icon": ElementProps<Icon>;
      "calcite-loader": ElementProps<Loader>;
      "calcite-notice": ElementProps<Notice>;
      "calcite-progress": ElementProps<Progress>;
      "calcite-slider": ElementProps<Slider>;
      "calcite-switch": ElementProps<Switch>;
      "arcgis-scene": ElementProps<ArcgisScene> & { map?: EsriMap | null };
    }
  }
}
