/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      colors: {
        orbit: {
          bg: "#050a14",
          panel: "#0b1324",
          card: "#0f1a30",
          border: "rgba(56, 189, 248, 0.16)",
          cyan: "#22d3ee",
          blue: "#3b82f6",
          emerald: "#10b981",
          amber: "#f59e0b",
        },
      },
      fontFamily: {
        sans: ["Inter", "Segoe UI", "system-ui", "sans-serif"],
        mono: ["JetBrains Mono", "Cascadia Code", "monospace"],
      },
      animation: {
        "orbit-spin": "spin 14s linear infinite",
        "orbit-spin-reverse": "orbitSpinReverse 10s linear infinite",
      },
      keyframes: {
        orbitSpinReverse: {
          from: { transform: "rotate(360deg)" },
          to: { transform: "rotate(0deg)" },
        },
      },
    },
  },
  plugins: [],
};
