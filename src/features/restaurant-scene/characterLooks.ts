export type HairStyle = "short" | "long" | "bun" | "curly" | "ponytail" | "wavy";

export interface CharacterLook {
  skin: string;
  skinShade: string;
  hair: string;
  hairStyle: HairStyle;
  top: string;
  topShade: string;
  accent: string;
  bottom: string;
  bottomShade: string;
  shoe: string;
  accessory?: "glasses" | "beard" | "earrings";
}

/** Guest wardrobe. New guests cycle through these so every party looks varied. */
export const GUEST_LOOKS: CharacterLook[] = [
  {
    skin: "#E8B58E", skinShade: "#D49C74", hair: "#2A1C15", hairStyle: "short",
    top: "#2F6E9E", topShade: "#245A82", accent: "#F2C14E", bottom: "#3B3A48", bottomShade: "#2E2D39", shoe: "#2A2320",
  },
  {
    skin: "#C98E62", skinShade: "#B47A50", hair: "#18110D", hairStyle: "long",
    top: "#E0674F", topShade: "#C5523C", accent: "#F7D27A", bottom: "#5B4637", bottomShade: "#4A382C", shoe: "#3A2A22",
    accessory: "earrings",
  },
  {
    skin: "#8E5B3C", skinShade: "#7A4B30", hair: "#120D0A", hairStyle: "curly",
    top: "#2F8F5B", topShade: "#257549", accent: "#FFF4E0", bottom: "#2E3245", bottomShade: "#242838", shoe: "#1F1A18",
  },
  {
    skin: "#EBC29E", skinShade: "#D8A983", hair: "#4A2D1E", hairStyle: "bun",
    top: "#7C5FA8", topShade: "#674C8F", accent: "#F5B942", bottom: "#394253", bottomShade: "#2D3442", shoe: "#2B2524",
    accessory: "glasses",
  },
  {
    skin: "#A86C46", skinShade: "#925A37", hair: "#2E201A", hairStyle: "ponytail",
    top: "#F2A541", topShade: "#D98E2E", accent: "#FFFFFF", bottom: "#4B3B47", bottomShade: "#3C2F39", shoe: "#2A2320",
  },
  {
    skin: "#D9A57C", skinShade: "#C28D64", hair: "#3B3B3B", hairStyle: "short",
    top: "#F4EFE6", topShade: "#DDD5C8", accent: "#C83927", bottom: "#56606E", bottomShade: "#46505D", shoe: "#3B2F2A",
    accessory: "beard",
  },
  {
    skin: "#B97E55", skinShade: "#A36A43", hair: "#1C1410", hairStyle: "wavy",
    top: "#1F8A8A", topShade: "#167272", accent: "#F7D27A", bottom: "#6B4A3A", bottomShade: "#5A3D30", shoe: "#2A2320",
    accessory: "earrings",
  },
  {
    skin: "#F0C9A8", skinShade: "#DDB08C", hair: "#6B4226", hairStyle: "curly",
    top: "#C2456B", topShade: "#A63758", accent: "#FFFFFF", bottom: "#33384A", bottomShade: "#282C3B", shoe: "#2A2320",
  },
];

export const LOOK_COUNT = GUEST_LOOKS.length;

export const STAFF_LOOKS = {
  chef: {
    skin: "#B97E55", skinShade: "#A36A43", hair: "#1C1410", hairStyle: "short",
    top: "#FBFAF6", topShade: "#E7E1D6", accent: "#E64A35", bottom: "#3A3636", bottomShade: "#2C2929", shoe: "#222",
    accessory: "beard",
  },
  waiter: {
    skin: "#C98E62", skinShade: "#B47A50", hair: "#1B130F", hairStyle: "short",
    top: "#FBF8F2", topShade: "#E6DFD3", accent: "#7A2E2E", bottom: "#2B2A33", bottomShade: "#202027", shoe: "#1C1A1A",
  },
  host: {
    skin: "#E0AC82", skinShade: "#CB9469", hair: "#1E140F", hairStyle: "bun",
    top: "#C83927", topShade: "#A92E1F", accent: "#F5B942", bottom: "#5A2A22", bottomShade: "#47211B", shoe: "#2A2320",
    accessory: "earrings",
  },
} satisfies Record<string, CharacterLook>;
