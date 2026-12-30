import { Composition } from "remotion";
import { Promo } from "./Promo";
import { FPS, HEIGHT, WIDTH } from "./theme";

export const RemotionRoot: React.FC = () => (
  <Composition
    id="GhostBackupPromo"
    component={Promo}
    durationInFrames={960}
    fps={FPS}
    width={WIDTH}
    height={HEIGHT}
  />
);
