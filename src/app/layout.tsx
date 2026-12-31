import type { Metadata, Viewport } from "next";
import { Fraunces, Plus_Jakarta_Sans } from "next/font/google";
import { Suspense } from "react";
import { BrowserOnly } from "@/components/layout/BrowserOnly";
import { LiveVisit } from "@/components/layout/LiveVisit";
import { SessionBootstrap } from "@/components/layout/SessionBootstrap";
import { IS_LIVE } from "@/config/appMode";
import { ServiceHoursRuntime } from "@/features/hours/useServiceHours";
import "./globals.css";

const jakarta = Plus_Jakarta_Sans({
  variable: "--font-jakarta",
  subsets: ["latin"],
  display: "swap",
});

const fraunces = Fraunces({
  variable: "--font-fraunces",
  subsets: ["latin"],
  axes: ["SOFT", "opsz"],
  display: "swap",
});

export const metadata: Metadata = {
  title: {
    default: "Baratie · Dine-in ordering",
    template: "%s · Baratie",
  },
  description: "Choose your table, explore the menu and order with Aaru, Baratie's AI dining assistant.",
  applicationName: "Baratie",
};

export const viewport: Viewport = {
  themeColor: "#FFF9F2",
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  interactiveWidget: "resizes-content",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className={`${jakarta.variable} ${fraunces.variable} h-full antialiased`}>
      <body className="min-h-full">
        {IS_LIVE ? (
          <Suspense fallback={null}>
            <BrowserOnly reason="The visit's backend session is kept in a browser cookie.">
              <LiveVisit />
            </BrowserOnly>
          </Suspense>
        ) : (
          <SessionBootstrap />
        )}
        <Suspense fallback={null}>
          <BrowserOnly reason="Service hours follow the server's clock, read from the browser.">
            <ServiceHoursRuntime />
          </BrowserOnly>
        </Suspense>
        {children}
      </body>
    </html>
  );
}
