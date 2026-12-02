const ViewCutShip = {
  emits: ["msg"],
  data() {
    return {
      desk: null,
      reels: [],
      form: { order_code: "", reel_id: null, cut_m: 100, dest: "", note: "", mode: "formal" },
    };
  },
  computed: {
    blockedMap() {
      const m = {};
      if (this.desk && this.desk.blocked_reels) {
        for (const b of this.desk.blocked_reels) m[b.reel_id] = b;
      }
      return m;
    },
    blockedList() {
      return Object.values(this.blockedMap);
    },
  },
  async mounted() {
    await this.reload();
  },
  methods: {
    async reload() {
      try {
        this.desk = (await RopeApi.cutDesk()).data;
        this.reels = (await RopeApi.reels()).items || [];
      } catch (e) {
        this.$emit("msg", e.message);
      }
    },
    reelLabel(r) {
      const b = this.blockedMap[r.id];
      return `${r.reel_code} 余${r.residual_m}` + (b ? " · 不合格禁发运" : "");
    },
    async create() {
      if (this.blockedMap[Number(this.form.reel_id)]) {
        this.$emit("msg", "该卷盘破断检不合格，禁发运");
        return;
      }
      try {
        await RopeApi.cutCreate({
          order_code: this.form.order_code,
          reel_id: Number(this.form.reel_id),
          cut_m: Number(this.form.cut_m),
          dest: this.form.dest,
          note: this.form.note,
          mode: this.form.mode,
        });
        this.$emit("msg", "发运单已提交");
        await this.reload();
      } catch (e) {
        this.$emit("msg", e.message);
      }
    },
    async promote(id) {
      try {
        await RopeApi.cutPromote(id);
        this.$emit("msg", "影子发运已升正");
        await this.reload();
      } catch (e) {
        this.$emit("msg", e.message);
      }
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>裁切发运</h2>
      <p style="color:#9aadc2">正式发运须有合格正式检定并立即扣余长；影子单升正时再扣。不合格卷盘禁发运。</p>
      <div class="row">
        <label>单号<input v-model="form.order_code"/></label>
        <label>卷盘
          <select v-model="form.reel_id">
            <option :value="null">选择</option>
            <option v-for="r in reels" :key="r.id" :value="r.id" :disabled="!!blockedMap[r.id]">{{ reelLabel(r) }}</option>
          </select>
        </label>
        <label>裁切米<input type="number" v-model.number="form.cut_m"/></label>
        <label>去向<input v-model="form.dest"/></label>
        <label>模式
          <select v-model="form.mode"><option value="formal">正式</option><option value="shadow">影子</option></select>
        </label>
        <button class="btn" @click="create">提交</button>
      </div>
    </div>
    <div class="panel" v-if="desk && blockedList.length">
      <h2>禁发运 · 破断检不合格</h2>
      <table>
        <thead><tr><th>卷盘</th><th>等级</th><th>发运判定</th></tr></thead>
        <tbody>
          <tr v-for="b in blockedList" :key="b.reel_id">
            <td>{{ b.reel_id }}</td>
            <td><span class="tag bad">{{ b.grade }}</span></td>
            <td><span class="tag bad">{{ b.ship_verdict }}</span></td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="panel" v-if="desk">
      <h2>正式发运 · 合计 {{ desk.total_cut_m }} 米</h2>
      <table>
        <thead><tr><th>单号</th><th>卷盘</th><th>米</th><th>去向</th></tr></thead>
        <tbody>
          <tr v-for="o in desk.formal" :key="o.id">
            <td>{{ o.order_code }}</td><td>{{ o.reel_id }}</td><td>{{ o.cut_m }}</td><td>{{ o.dest }}</td>
          </tr>
        </tbody>
      </table>
      <h2 style="margin-top:14px">影子发运</h2>
      <table>
        <thead><tr><th>单号</th><th>卷盘</th><th>米</th><th></th></tr></thead>
        <tbody>
          <tr v-for="o in desk.shadow" :key="o.id">
            <td>{{ o.order_code }}</td><td>{{ o.reel_id }}</td><td>{{ o.cut_m }}</td>
            <td><button class="btn secondary" @click="promote(o.id)">升正</button></td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>`,
};
