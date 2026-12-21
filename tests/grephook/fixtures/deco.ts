@Component({
  selector: 'x',
})
export class Cmp {
  @Input()
  name = '';

  @HostListener('click')
  onClick() {
    return 1;
  }
}
