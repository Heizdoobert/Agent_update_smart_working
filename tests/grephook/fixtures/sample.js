function plain(a) {
  return a;
}

class Widget {
  render() {
    return plain(1);
  }
}

const fn = function () {
  return 2;
};

const total = plain(3);
