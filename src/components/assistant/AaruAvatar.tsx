import "./aaru.css";
import { useId } from "react";
import type { AssistantMood } from "@/types/assistant";
import { cn } from "@/utils/cn";

const SKIN = "#C98E62";
const SKIN_SHADE = "#B47A50";
const HAIR = "#1E140F";
const VEST = "#7A2E2E";
const EYE = "#2A1E18";

const MOOD_LABELS: Record<AssistantMood, string> = {
  idle: "Aaru is ready to help",
  greeting: "Aaru is waving hello",
  thinking: "Aaru is thinking",
  checking: "Aaru is checking with the kitchen",
  waiting: "Aaru is waiting for your choice",
  success: "Aaru is giving a thumbs up",
  unable: "Aaru looks apologetic",
};

/**
 * Aaru, the AI dining assistant: a friendly waiter drawn in the same style as
 * the guests on the restaurant floor. Each mood swaps a few parts (eyes,
 * mouth, hands, props) and runs a small CSS animation.
 */
export function AaruAvatar({ mood, size = 56, className }: { mood: AssistantMood; size?: number; className?: string }) {
  const uid = useId().replace(/:/g, "");
  const bg = `aaru-bg-${uid}`;
  const clip = `aaru-clip-${uid}`;
  return (
    <span className={cn("aaru inline-block shrink-0", className)} data-mood={mood} style={{ width: size, height: size }} role="img" aria-label={MOOD_LABELS[mood]}>
      <svg viewBox="0 0 120 120" width={size} height={size} aria-hidden="true">
        <defs>
          <radialGradient id={bg} cx="50%" cy="35%" r="70%">
            <stop offset="0" stopColor="#FFF4DF" />
            <stop offset="1" stopColor="#F7D9AE" />
          </radialGradient>
          <clipPath id={clip}>
            <circle cx="60" cy="60" r="58" />
          </clipPath>
        </defs>
        <circle cx="60" cy="60" r="58" fill={`url(#${bg})`} />
        <g clipPath={`url(#${clip})`}>
          <g className="aaru-body">
            {/* shoulders, shirt, vest, bow tie */}
            <path d="M18,124 C18,100 34,88 60,88 C86,88 102,100 102,124 Z" fill="#FBF8F2" />
            <path d="M22,124 C24,104 36,93 49,90 L60,112 L71,90 C84,93 96,104 98,124 Z" fill={VEST} />
            <circle cx="60" cy="108" r="1.6" fill="#F5B942" />
            <circle cx="60" cy="117" r="1.6" fill="#F5B942" />
            <path d="M52,90 L60,96 L68,90 L68,99 L60,94 L52,99 Z" fill="#F5B942" />
            <rect x="54" y="80" width="12" height="11" rx="4" fill={SKIN_SHADE} />
          </g>

          {/* hands & props (one visible per mood) */}
          <g className="m-greeting aaru-wave">
            <path d="M92,124 L96,86" stroke="#FBF8F2" strokeWidth="11" strokeLinecap="round" />
            <circle cx="96.5" cy="80" r="7.5" fill={SKIN} />
            <path d="M92,74 L91,69 M96,72.5 L96,67 M100,73.5 L101.5,68.5" stroke={SKIN} strokeWidth="3.4" strokeLinecap="round" />
          </g>
          <g className="m-success aaru-thumb">
            <path d="M90,124 L92,94" stroke="#FBF8F2" strokeWidth="11" strokeLinecap="round" />
            <rect x="85" y="80" width="15" height="14" rx="5" fill={SKIN} />
            <rect x="89" y="68" width="6" height="15" rx="3" fill={SKIN} />
          </g>
          <g className="m-thinking">
            <path d="M80,124 C78,112 76,104 72,98" stroke="#FBF8F2" strokeWidth="11" strokeLinecap="round" />
            <circle cx="71" cy="90" r="6.5" fill={SKIN} />
          </g>
          <g className="m-checking aaru-pad">
            <rect x="26" y="92" width="26" height="30" rx="3" fill="#FFFDF8" stroke="#D8CFC2" strokeWidth="1.4" transform="rotate(-10 39 107)" />
            <path d="M31,100 L46,98 M31.5,105 L44,103 M32,110 L46,108" stroke="#C9B8A6" strokeWidth="1.6" strokeLinecap="round" />
            <g className="aaru-pen">
              <path d="M58,112 L44,100" stroke="#3A3F45" strokeWidth="2.6" strokeLinecap="round" />
              <circle cx="60" cy="114" r="5.5" fill={SKIN} />
            </g>
          </g>
          <g className="m-unable">
            <path d="M28,124 C30,104 30,90 34,78" stroke="#FBF8F2" strokeWidth="11" strokeLinecap="round" />
            <circle cx="36" cy="72" r="6.5" fill={SKIN} />
          </g>

          <g className="aaru-head">
            <circle cx="33.5" cy="60" r="5" fill={SKIN_SHADE} />
            <circle cx="86.5" cy="60" r="5" fill={SKIN_SHADE} />
            <circle cx="60" cy="58" r="27" fill={SKIN} />
            <path d="M33,56 C31,36 46,28 61,28 C77,28 90,37 87,57 C84,48 77,43 68,42 C62,45 52,46 42,45 C38,48 35,52 33,56 Z" fill={HAIR} />
            <path d="M61,30 C56,35 50,39 42,40" stroke="#3A2A20" strokeWidth="1.4" fill="none" opacity="0.6" />

            {/* eyebrows */}
            <g className="brows-normal">
              <path d="M44,49 Q49,46.5 54,48.5 M66,48.5 Q71,46.5 76,49" stroke={HAIR} strokeWidth="2.2" fill="none" strokeLinecap="round" />
            </g>
            <g className="brows-sorry">
              <path d="M44,47 Q49,48 54,51 M66,51 Q71,48 76,47" stroke={HAIR} strokeWidth="2.2" fill="none" strokeLinecap="round" />
            </g>

            {/* eyes */}
            <g className="eyes-open aaru-eyes">
              <ellipse cx="49" cy="58" rx="3.2" ry="3.8" fill={EYE} />
              <ellipse cx="71" cy="58" rx="3.2" ry="3.8" fill={EYE} />
              <circle cx="50.2" cy="56.6" r="1" fill="#fff" />
              <circle cx="72.2" cy="56.6" r="1" fill="#fff" />
            </g>
            <g className="eyes-up">
              <ellipse cx="51" cy="55.5" rx="3.2" ry="3.8" fill={EYE} />
              <ellipse cx="73" cy="55.5" rx="3.2" ry="3.8" fill={EYE} />
            </g>
            <g className="eyes-down">
              <path d="M45.5,59 Q49,61.5 52.5,59 M67.5,59 Q71,61.5 74.5,59" stroke={EYE} strokeWidth="2.6" fill="none" strokeLinecap="round" />
            </g>
            <g className="eyes-happy">
              <path d="M45,59 Q49,54 53,59 M67,59 Q71,54 75,59" stroke={EYE} strokeWidth="2.8" fill="none" strokeLinecap="round" />
            </g>

            <ellipse cx="42" cy="67" rx="4.5" ry="2.6" fill="#F08C7A" opacity="0.45" />
            <ellipse cx="78" cy="67" rx="4.5" ry="2.6" fill="#F08C7A" opacity="0.45" />

            {/* mouths */}
            <path className="mouth-smile" d="M53,70 Q60,76 67,70" stroke="#7A3B2B" strokeWidth="2.4" fill="none" strokeLinecap="round" />
            <path className="mouth-big" d="M51,69 Q60,80 69,69 Z" fill="#7A3B2B" />
            <path className="mouth-flat" d="M54,72 Q60,70 66,72" stroke="#7A3B2B" strokeWidth="2.4" fill="none" strokeLinecap="round" />
            <path className="mouth-o" d="M57,71.5 a3,3.4 0 1,0 6,0 a3,3.4 0 1,0 -6,0" fill="#7A3B2B" />

            <path className="m-unable aaru-sweat" d="M84,40 C87,45 88,48 85.5,50 C83,51.5 81,49 82,46 Z" fill="#7CC0DA" />
          </g>

          {/* thought dots and sparkles */}
          <g className="m-thinking aaru-dots">
            <circle cx="92" cy="30" r="3.2" fill="#C9B8A6" />
            <circle cx="100" cy="22" r="4" fill="#C9B8A6" />
            <circle cx="108" cy="13" r="4.8" fill="#C9B8A6" />
          </g>
          <g className="m-checking aaru-dots">
            <circle cx="92" cy="28" r="3.2" fill="#E64A35" />
            <circle cx="101" cy="28" r="3.2" fill="#F5B942" />
            <circle cx="110" cy="28" r="3.2" fill="#27864A" />
          </g>
          <g className="m-success aaru-sparkles">
            <path d="M22,26 L24,32 L30,34 L24,36 L22,42 L20,36 L14,34 L20,32 Z" fill="#F5B942" />
            <path d="M100,40 L101.4,44 L105.4,45.4 L101.4,46.8 L100,50.8 L98.6,46.8 L94.6,45.4 L98.6,44 Z" fill="#F5B942" />
          </g>
        </g>
        <circle cx="60" cy="60" r="58" fill="none" stroke="#fff" strokeWidth="3" />
      </svg>
    </span>
  );
}
