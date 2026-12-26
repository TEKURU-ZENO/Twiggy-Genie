export default {
  content: ["./index.html", "./src/**/*.{js,jsx,ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ['"Anek Latin Variable"', '"Segoe UI"', "system-ui", "sans-serif"],
      },
      colors: {
        steel: { DEFAULT: "#E6EBED", dark: "#C9D3D6", deep: "#51626A" },
        leaf: { DEFAULT: "#14583A", deep: "#0D4029", vein: "#1F6E4A", mist: "#CFE5D6" },
        turmeric: { DEFAULT: "#F6B92B", dark: "#E0A212" },
        chilli: { DEFAULT: "#A92C1A", wash: "#F8E3DF" },
        ink: "#13231C",
      },
    },
  },
  plugins: [],
};
