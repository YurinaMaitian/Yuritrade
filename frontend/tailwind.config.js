/** @type {import('tailwindcss').Config} */
// v232 数字账房设计系统：宣纸/墨/朱砂/松绿/藤黄——语义色板，禁止再写死 hex
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        paper: "#f4efe3",      // 宣纸底
        card:  "#fffdf7",      // 账页
        wash:  "#f5ecd9",      // 淡染
        line:  "#e3d9c2",      // 栏线
        "line-strong": "#d8cdb8",
        ink:   "#2a251e",      // 墨色
        "ink-soft": "#5a4d37",
        "ink-faint": "#8a7d63",
        gold:  "#8a6a1f",      // 藤黄（深）
        "gold-warm": "#b06a2f",
        pine:  "#2f6b4f",      // 松绿（利好）
        verm:  "#b0452e",      // 朱砂（风险/利空）
        "verm-deep": "#8a2f2f",
        "verm-wash": "#fde8e8",
      },
      fontFamily: {
        serif: ['"Noto Serif SC"', '"Songti SC"', '"STSong"', "serif"],
        sans:  ['"Noto Sans SC"', '"PingFang SC"', '"Microsoft YaHei"', "sans-serif"],
        mono:  ['"JetBrains Mono"', '"SFMono-Regular"', "Consolas", "monospace"],
      },
    },
  },
  plugins: [],
};
