/** @type {import('tailwindcss').Config} */
module.exports = {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: {
          DEFAULT: "#16202A",
          soft: "#2D3B48",
          muted: "#52606D",
          subtle: "#7B8794",
        },
        coral: {
          DEFAULT: "#E85D3F",
          hover: "#D44D30",
          soft: "#FDF1EE",
          border: "#F8CEC4",
        },
        road: {
          DEFAULT: "#2563EB",
          soft: "#EFF6FF",
          border: "#BFDBFE",
        },
        trail: {
          DEFAULT: "#0D9488",
          soft: "#F0FDFA",
          border: "#99F6E4",
        },
        canvas: "#F6F7F9",
      },
      boxShadow: {
        card: "0 1px 2px rgba(22, 32, 42, 0.04), 0 1px 1px rgba(22, 32, 42, 0.02)",
        float: "0 12px 32px rgba(22, 32, 42, 0.14), 0 2px 6px rgba(22, 32, 42, 0.06)",
        drawer: "-8px 0 32px rgba(22, 32, 42, 0.14)",
      },
    },
  },
  plugins: [],
};
